"""The flags answer — ``GET /api/flags`` on the hub and on a host: every live flag the process answers for and whether
it is on, and the ones its ``[flags]`` table changed."""

from __future__ import annotations

from typing import Final, Literal, Self

from pydantic import BaseModel

from winter_fleet.wire.base import WireModel
from winter_fleet.wire.problem import CommonProblemMembers, ProblemDetails


class FlagsResponse(BaseModel):
    """An open map, so adding or retiring a flag never changes the OpenAPI document."""

    flags: dict[str, bool]
    overridden: list[str]


class FlagOff(WireModel):
    """The ``detail`` of a ``404``: the route, field, command or option is held behind a flag that is off. ``flag``
    names the flag; ``message`` says so in the operator's words."""

    code: Literal["flag_off"] = "flag_off"
    flag: str
    message: str

    @classmethod
    def of(cls, flag: str) -> Self:
        """The refusal for ``flag``, with the one message text every surface shows."""
        return cls(flag=flag, message=f"not available yet: it is behind the flag {flag}, which is off")


class FlagOffResponse(BaseModel):
    """The body of a ``404`` from a route a flag holds: the refusal, under ``detail``."""

    detail: FlagOff


class FlagOffProblem(CommonProblemMembers[Literal["urn:blizzard:problem:flag-off"], FlagOff]):
    """The ``404`` of a route a flag holds, as a problem. Its ``detail`` stays the object the refusal has always
    carried, which a client before problem details reads."""

    status: int | None = None


class HubFlagOffProblem(ProblemDetails[Literal["urn:blizzard:problem:flag-off"]]):
    """A hub route is held behind a disabled flag."""

    flag: str


FLAG_OFF: Final = "urn:blizzard:problem:flag-off"


FLAGS_PROBLEM_TYPES: frozenset[str] = frozenset({FLAG_OFF})
