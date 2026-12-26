"""``GET /api/users`` / ``POST /api/users/{user_id}/role`` — deprecated aliases of ``GET /api/members`` and
``PUT``/``DELETE /api/members/{user_id}`` (``src/winter_fleet/hub/api/members.py``), acting in the request's tenant.

They keep their former shape: a member's ``role`` reads ``superuser`` for a hub administrator, and assigning ``pending``
revokes the membership. The listing holds the tenant's members alone, and a user id that is no member answers ``404``
exactly as one that does not exist. Gated on ``user:manage`` in the tenant; the membership rules and their answers are
the members routes' own.
"""

from __future__ import annotations

from functools import partial
from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends

from winter_fleet.auth_core import Permission, Role
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.hub.api import problems_admin
from winter_fleet.hub.api.access import RequestAccess, gate
from winter_fleet.hub.api.auth import reject_runner_principal
from winter_fleet.hub.api.auth_session import tenant_bound
from winter_fleet.hub.api.members import change_membership, identity_views, tenant_of
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.auth.grants import GrantChoices
from winter_fleet.hub.auth.identities import IReadIdentityRepository
from winter_fleet.hub.auth.memberships import Member, TenantMembers
from winter_fleet.hub.auth.models import Identity, ResolvedIdentity, wire_role
from winter_fleet.hub.auth.users import IReadUserRepository
from winter_fleet.hub.events.broker import EventBroker
from winter_fleet.wire.user import RoleAssignmentRequest, UserView

router = APIRouter(
    prefix="/api",
    tags=["auth"],
    deprecated=True,
    dependencies=[Depends(reject_runner_principal), Depends(tenant_bound)],
)

_Manager = Annotated[ResolvedIdentity, Depends(gate(Permission.USER_MANAGE))]


def _user_view(member: Member, *, identities: list[Identity], choices: GrantChoices) -> UserView:
    user = member.user
    revoke = [Role.PENDING] if choices.revocable(user.user_id) else []
    return UserView(
        user_id=user.user_id,
        username=user.username,
        display_name=user.display_name,
        email=user.email,
        role=wire_role(member.role, hub_admin=member.hub_admin),
        created_at=iso_utc(user.created_at),
        identities=identity_views(identities),
        assignable_roles=[*revoke, *choices.assignable(user.user_id)],
    )


@router.get("/users", response_model=list[UserView])
@inject_sync
def list_users(
    members_of: FromDishka[TenantMembers], identity_reads: FromDishka[IReadIdentityRepository], actor: _Manager
) -> list[UserView]:
    """Every member of the request's tenant, in this listing's former shape; ``GET /api/members`` supersedes it."""
    members = members_of.listing(tenant_of(actor))
    identities = identity_reads.list_for_users([m.user.user_id for m in members])
    choices = members_of.choices(actor, tenant=tenant_of(actor))
    return [_user_view(m, identities=identities.get(m.user.user_id, []), choices=choices) for m in members]


@router.post("/users/{user_id}/role", response_model=UserView)
@inject_sync
def assign_role(
    user_id: str,
    body: RoleAssignmentRequest,
    users: FromDishka[IReadUserRepository],
    members_of: FromDishka[TenantMembers],
    identity_reads: FromDishka[IReadIdentityRepository],
    events: FromDishka[EventBroker],
    access: RequestAccess,
    actor: _Manager,
) -> UserView:
    """Give ``user_id`` ``role`` in the request's tenant — ``pending`` revokes the membership — under the members
    routes' rules and answers. ``superuser`` names the hub administrator role, which no membership change grants
    (``403``); an unknown role string answers ``400``."""
    try:
        to_role = Role(body.role)
    except ValueError as exc:
        raise ProblemHTTPException(partial(problems_admin.unknown_role_problem, f"unknown role {body.role!r}")) from exc
    if to_role is Role.SUPERUSER:
        raise ProblemHTTPException(
            partial(problems_admin.role_not_assignable_problem, "superuser is not assignable through the API")
        )
    member = change_membership(
        users, members_of, events, access, actor, user_id, None if to_role is Role.PENDING else to_role
    )
    return _user_view(
        member,
        identities=identity_reads.list_for_user(user_id),
        choices=members_of.choices(actor, tenant=member.tenant),
    )
