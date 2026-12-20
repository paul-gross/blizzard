"""Setup named-command collections and their typed refusals."""

from typing import Annotated, Final, Literal

from pydantic import BaseModel, Field

from winter_fleet.foundation.check_definitions import CHECK_SLUG_PATTERN, CheckField, CheckPolicy, CheckScope
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.wire.base import WireModel
from winter_fleet.wire.problem import ProblemDetails
from winter_fleet.wire.vocabulary import OPEN


class CheckDefinitionRequest(BaseModel, extra="forbid"):
    slug: str = Field(pattern=CHECK_SLUG_PATTERN)
    command: str = Field(repr=False)
    policy: CheckPolicy = "always"


class CheckDefinition(WireModel):
    slug: str
    command: str = Field(repr=False)
    policy: Annotated[CheckPolicy | Unrecognized, OPEN]


class EffectiveCheck(CheckDefinition):
    source: Annotated[CheckScope | Unrecognized, OPEN]
    overrides: bool


class CheckCollection(WireModel):
    revision: int
    local: list[CheckDefinition]
    effective: list[EffectiveCheck]


CHECK_NOT_FOUND: Final = "urn:blizzard:problem:check-not-found"
CHECK_EXISTS: Final = "urn:blizzard:problem:check-exists"
STALE_CHECKS: Final = "urn:blizzard:problem:stale-checks"
INVALID_CHECK: Final = "urn:blizzard:problem:invalid-check"


class CheckNotFoundProblem(ProblemDetails[Literal["urn:blizzard:problem:check-not-found"]]):
    """No active owner or no local definition with this slug."""


class CheckExistsProblem(ProblemDetails[Literal["urn:blizzard:problem:check-exists"]]):
    field: Literal["slug"]


class StaleChecksProblem(ProblemDetails[Literal["urn:blizzard:problem:stale-checks"]]):
    revision: int


class InvalidCheckProblem(ProblemDetails[Literal["urn:blizzard:problem:invalid-check"]]):
    field: Annotated[CheckField | Unrecognized, OPEN]


CHECK_PROBLEM_TYPES: frozenset[str] = frozenset({CHECK_NOT_FOUND, CHECK_EXISTS, STALE_CHECKS, INVALID_CHECK})
