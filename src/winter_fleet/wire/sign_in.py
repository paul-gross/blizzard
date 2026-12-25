"""``POST /api/fleet/sign-ins/confirm`` — whether a person a runner or host signed in may still be signed in there."""

from __future__ import annotations

from typing import Annotated, Final, Literal

from pydantic import BaseModel

from winter_fleet.auth_core import Permission, Role
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.wire.base import WireModel
from winter_fleet.wire.problem import ProblemDetails
from winter_fleet.wire.vocabulary import OPEN


class SignInEndedProblem(ProblemDetails[Literal["urn:blizzard:problem:sign-in-ended"]]):
    """The person may no longer be signed in here; why is deliberately not carried."""


SIGN_IN_ENDED: Final = "urn:blizzard:problem:sign-in-ended"


SIGN_IN_PROBLEM_TYPES: frozenset[str] = frozenset({SIGN_IN_ENDED})


class SignInConfirmRequest(BaseModel):
    """The person to confirm, by the ``sub`` their sign-in token carried."""

    user_id: str


class SignInConfirmResponse(WireModel):
    """The confirmed person: their username, a built-in role's name — ``guest`` for a role the tenant defined — and
    the verbs they hold across the credential's tenant, sorted."""

    username: str
    role: Annotated[Role | Unrecognized, OPEN]
    verbs: list[Annotated[Permission | Unrecognized, OPEN]]
