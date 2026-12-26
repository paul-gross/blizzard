"""Invitation routes — issue, list and revoke the request's tenant's invitations.

They act in the request's tenant like any member route, gated on ``USER_MANAGE`` there, and admit the hub
administrator in any tenant without a membership through ``MEMBERSHIP_GRANT_ANY`` — so a tenant with no admin yet can
be given one. They read and write invitations and nothing else of the tenant's. A tenant admin invites by address and
never learns whether that address already has an account: no answer here depends on it."""

from __future__ import annotations

from datetime import datetime
from functools import partial
from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, status

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.hub.api import problems_admin
from winter_fleet.hub.api.access import RequestAccess, gate
from winter_fleet.hub.api.auth import reject_runner_principal
from winter_fleet.hub.api.auth_session import TenantBoundAdmitting
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.auth.grants import VerbLacked
from winter_fleet.hub.auth.invitations import (
    InvitationAlreadyResolved,
    InvitationNotFound,
    InvitationOutcomeKind,
    InvitationRecord,
    InvitationService,
)
from winter_fleet.hub.auth.models import ResolvedIdentity
from winter_fleet.wire.invitation import (
    InvitationCreateRequest,
    InvitationCreateResponse,
    InvitationListResponse,
    InvitationView,
)

router = APIRouter(
    prefix="/api",
    tags=["invitations"],
    dependencies=[
        Depends(reject_runner_principal),
        Depends(TenantBoundAdmitting(Permission.MEMBERSHIP_GRANT_ANY)),
    ],
)

#: ``USER_MANAGE`` in the request's tenant, or the hub administrator's ``MEMBERSHIP_GRANT_ANY``.
_INVITATION_MANAGER = gate(Permission.USER_MANAGE, or_hub=Permission.MEMBERSHIP_GRANT_ANY)

Manager = Annotated[ResolvedIdentity, Depends(_INVITATION_MANAGER)]


def invitation_view(record: InvitationRecord, *, now: datetime) -> InvitationView:
    invitation = record.invitation
    outcome = record.outcome
    return InvitationView(
        invitation_id=invitation.invitation_id,
        email=invitation.email,
        role=invitation.role,
        created_by=invitation.created_by,
        created_at=iso_utc(invitation.created_at),
        expires_at=iso_utc(invitation.expires_at),
        state=record.state(now),
        accepted_by=(
            outcome.actor_user_id if outcome is not None and outcome.kind is InvitationOutcomeKind.ACCEPTED else None
        ),
    )


@router.post("/invitations", response_model=InvitationCreateResponse, status_code=status.HTTP_201_CREATED)
@inject_sync
def create_invitation(
    request: InvitationCreateRequest,
    invitations: FromDishka[InvitationService],
    clock: FromDishka[IClock],
    identity: Manager,
    access: RequestAccess,
) -> InvitationCreateResponse:
    """Invite ``email`` into the tenant as ``role``. The link's token is returned this once; only its hash is kept."""
    try:
        issued = invitations.issue(
            email=request.email, role=request.role, lifetime_days=request.expires_in, actor=identity.principal()
        )
    except VerbLacked as exc:
        raise access.lacking(exc) from exc
    return InvitationCreateResponse(
        invitation=invitation_view(issued.record, now=clock.now()), token=issued.token.plaintext
    )


@router.get("/invitations", response_model=InvitationListResponse, dependencies=[Depends(_INVITATION_MANAGER)])
@inject_sync
def list_invitations(invitations: FromDishka[InvitationService], clock: FromDishka[IClock]) -> InvitationListResponse:
    """Every invitation of the tenant with its state — never a link."""
    now = clock.now()
    return InvitationListResponse(invitations=[invitation_view(r, now=now) for r in invitations.list()])


@router.post(
    "/invitations/{invitation_id}/revocations",
    response_model=InvitationView,
    status_code=status.HTTP_201_CREATED,
)
@inject_sync
def revoke_invitation(
    invitation_id: str,
    invitations: FromDishka[InvitationService],
    clock: FromDishka[IClock],
    identity: Manager,
    access: RequestAccess,
) -> InvitationView:
    """Revoke a live or expired invitation: 404 for one the tenant does not hold, 409 for one already accepted or
    revoked."""
    try:
        record = invitations.revoke(invitation_id, actor=identity.principal())
    except InvitationNotFound as exc:
        raise ProblemHTTPException(partial(problems_admin.invitation_not_found_problem, str(exc))) from exc
    except VerbLacked as exc:
        raise access.lacking(exc) from exc
    except InvitationAlreadyResolved as exc:
        raise ProblemHTTPException(partial(problems_admin.invitation_already_resolved_problem, str(exc))) from exc
    return invitation_view(record, now=clock.now())
