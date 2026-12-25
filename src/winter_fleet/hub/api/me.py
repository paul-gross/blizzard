"""``GET /api/me`` — the resolved identity, every tenant it holds a membership in, and in the tenant the request
resolves the grants it holds there, what they reach, and the permissions of its tenant-wide grant.

Public plane (no ``require(<permission>)``) and hub-level: a person with no membership must
reach this route to discover it, and a client reads it to choose a tenant before calling any
tenant route. It is the one route that distinguishes *anonymous* (no or expired session —
401) from *denied* (a resolved identity lacking a permission — 403), resolving the identity
directly."""

from __future__ import annotations

from dataclasses import dataclass

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from winter_fleet.auth_core import Permission, Role
from winter_fleet.foundation.roles import dto
from winter_fleet.foundation.tenants import DEPRECATED_TENANT_HEADER, TENANT_HEADER
from winter_fleet.hub.api.auth_session import resolve_identity
from winter_fleet.hub.api.problem_rendering import problem_response
from winter_fleet.hub.api.problems import authentication_required_problem
from winter_fleet.hub.api.resolution import present
from winter_fleet.hub.auth.grants import IReadTenantGrants
from winter_fleet.hub.auth.memberships import IReadMembershipRepository, Membership
from winter_fleet.hub.auth.models import ResolvedIdentity
from winter_fleet.hub.auth.permissions import permissions_for, with_hub
from winter_fleet.hub.auth.reach import EMPTY_REACH, EVERY_VERB, Grant, Reach, Tenant, reach_of, tenant_role
from winter_fleet.hub.auth.service import ASSIGNABLE_ROLES, AuthService
from winter_fleet.hub.auth.sessions import IReadSessionRepository
from winter_fleet.hub.config import AUTH_MODE_NONE, HubConfig
from winter_fleet.hub.open_tenants import OpenTenants
from winter_fleet.hub.tenancy import TenantId
from winter_fleet.wire.me import AreaRef, GrantRef, MeResponse, MeTenant, ReachView, RoleRef

router = APIRouter(prefix="/api", tags=["auth"])


@router.get("/me", response_model=MeResponse)
@inject_sync
def me(
    request: Request,
    memberships_reader: FromDishka[IReadMembershipRepository | None],
    grants_reader: FromDishka[IReadTenantGrants | None],
    open_tenants: FromDishka[OpenTenants | None],
    sessions: FromDishka[IReadSessionRepository | None],
    auth: FromDishka[AuthService | None],
    config: FromDishka[HubConfig],
) -> MeResponse | JSONResponse:
    """Under ``auth.mode = "none"`` the implicit operator, holding every verb across every open tenant and a member
    of none; under ``oauth`` with a resolving session, the session's person, with what their grants reach in each
    tenant they belong to; under ``oauth`` with none, 401. A header naming a tenant the caller cannot enter resolves
    no tenant — never a 404 here."""
    mode = config.auth.mode
    # An unwired store answers before anything is asked of the caller's session.
    if mode != AUTH_MODE_NONE:
        present(memberships_reader, "membership repository")
        present(grants_reader, "grant repository")
    identity = resolve_identity(request, sessions, auth, config)
    if identity is None:
        return problem_response(
            authentication_required_problem(instance=request.url.path, detail="not authenticated"),
        )
    if mode == AUTH_MODE_NONE:
        held = _operator_tenants(open_tenants)
        only = held[0] if len(held) == 1 else None
    else:
        assert memberships_reader is not None and grants_reader is not None  # oauth resolved both above
        memberships = memberships_reader.memberships_for(identity.user_id)
        held = _open(present(open_tenants, "open tenants"), grants_reader, memberships, identity)
        # A headerless tenant route settles on the one membership in force, a closed tenant's counted.
        only = held[0] if len(memberships) == 1 and len(held) == 1 else None
    current, deprecated = request.headers.get(TENANT_HEADER), request.headers.get(DEPRECATED_TENANT_HEADER)
    named = current or deprecated
    resolved = next((t for t in held if t.tenant.tenant_id == named), None) if named else only
    if current and deprecated and current != deprecated:
        resolved = None  # two header spellings naming different tenants resolve none

    if resolved is None:
        role, permissions, grants, reach = None, permissions_for(None, identity.hub_admin), [], EMPTY_REACH
    else:
        role, permissions, grants, reach = (
            Role(resolved.tenant.role),
            resolved.permissions,
            resolved.grants,
            resolved.reach,
        )
    return MeResponse(
        user_id=identity.user_id,
        username=identity.username,
        display_name=identity.display_name,
        role=role,
        permissions=[*sorted(permissions)],
        assignable_roles=[*ASSIGNABLE_ROLES],
        tenants=[t.tenant for t in held],
        hub_admin=identity.hub_admin,
        public_url=config.public_address,
        grants=[_grant_ref(g) for g in grants],
        reach=_reach_view(reach),
        sign_in=mode != AUTH_MODE_NONE,
    )


@dto
@dataclass(frozen=True)
class _Held:
    """One tenant the caller acts in: its wire view, and the grants and reach behind it."""

    tenant: MeTenant
    grants: list[Grant]
    reach: Reach
    permissions: frozenset[Permission]


def _held(tenant: TenantId, name: str, grants: list[Grant], reach: Reach, role: Role, *, hub_admin: bool) -> _Held:
    permissions = with_hub(reach.tenant, hub_admin=hub_admin)
    view = MeTenant(tenant_id=tenant, name=name, role=role, permissions=[*sorted(permissions)])
    return _Held(tenant=view, grants=grants, reach=reach, permissions=permissions)


def _operator_tenants(open_tenants: OpenTenants | None) -> list[_Held]:
    """The implicit operator's: every verb across every open tenant, shown as ``admin``, holding no grant."""
    if open_tenants is None:
        return []
    every = open_tenants.every()
    return [_held(t, every[t], [], EVERY_VERB, Role.ADMIN, hub_admin=True) for t in sorted(every)]


def _open(
    open_tenants: OpenTenants, grants: IReadTenantGrants, memberships: list[Membership], identity: ResolvedIdentity
) -> list[_Held]:
    """``memberships``, each in a tenant that is still open, with what the person's grants there reach."""
    held: list[_Held] = []
    for m in memberships:
        name = open_tenants.name(m.tenant_id)
        if name is None:
            continue
        theirs = grants.grants_of(m.tenant_id, identity.user_id)
        held.append(
            _held(m.tenant_id, name, theirs, reach_of(theirs), tenant_role(theirs), hub_admin=identity.hub_admin)
        )
    return held


def _grant_ref(grant: Grant) -> GrantRef:
    area = (
        AreaRef(kind="tenant", project_id=None)
        if isinstance(grant.area, Tenant)
        else AreaRef(kind="project", project_id=grant.area.project_id)
    )
    return GrantRef(area=area, role=RoleRef(role_id=grant.role.role_id, name=grant.role.name))


def _reach_view(reach: Reach) -> ReachView:
    return ReachView(
        tenant=[*sorted(reach.tenant)],
        projects={p: [*sorted(verbs)] for p, verbs in sorted(reach.projects.items())},
    )
