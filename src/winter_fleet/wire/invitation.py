"""Invitation wire bodies — the create request and response, the invitation view, and the listing."""

from __future__ import annotations

from typing import Annotated, Final, Literal

from pydantic import BaseModel, Field, StringConstraints

from winter_fleet.auth_core import Role
from winter_fleet.foundation.invitations import (
    DEFAULT_LIFETIME_DAYS,
    MAX_LIFETIME_DAYS,
    MIN_LIFETIME_DAYS,
    InvitationState,
)
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.wire.base import WireModel
from winter_fleet.wire.problem import ProblemDetails
from winter_fleet.wire.vocabulary import OPEN


class InvitationCreateRequest(BaseModel):
    """Invite ``email`` into the request's tenant as ``role``, for ``expires_in`` whole days."""

    #: The one address that may accept the invitation; stored lowercased.
    email: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[^@\s]+@[^@\s]+$")]
    #: A membership role: ``guest``, ``contributor`` or ``admin``.
    role: Role
    #: Whole days the invitation stays live.
    expires_in: Annotated[int, Field(strict=True, ge=MIN_LIFETIME_DAYS, le=MAX_LIFETIME_DAYS)] = DEFAULT_LIFETIME_DAYS


class InvitationView(WireModel):
    """One invitation as its tenant's admins see it — never its token."""

    invitation_id: str
    email: str
    role: Annotated[Role | Unrecognized, OPEN]
    #: The issuing user's id.
    created_by: str
    created_at: str
    expires_at: str
    state: Annotated[InvitationState | Unrecognized, OPEN]
    #: The accepting user's id — set only when ``state`` is ``accepted``.
    accepted_by: str | None = None


class InvitationCreateResponse(BaseModel):
    """The issued invitation and its token. The token appears in this response only, once; it cannot be
    read back later."""

    invitation: InvitationView
    token: str


class InvitationListResponse(BaseModel):
    """Every invitation of the request's tenant, oldest first."""

    invitations: list[InvitationView]


INVITATION_NOT_FOUND: Final = "urn:blizzard:problem:invitation-not-found"


INVITATION_ALREADY_RESOLVED: Final = "urn:blizzard:problem:invitation-already-resolved"


class InvitationNotFoundProblem(ProblemDetails[Literal["urn:blizzard:problem:invitation-not-found"]]):
    """The tenant holds no such invitation."""


class InvitationAlreadyResolvedProblem(ProblemDetails[Literal["urn:blizzard:problem:invitation-already-resolved"]]):
    """The invitation was already accepted or revoked."""


INVITATION_PROBLEM_TYPES: frozenset[str] = frozenset({INVITATION_NOT_FOUND, INVITATION_ALREADY_RESOLVED})
