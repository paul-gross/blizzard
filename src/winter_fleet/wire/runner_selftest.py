"""Runner selftest responses."""

from __future__ import annotations

from typing import Annotated, Final

from pydantic import BaseModel

from winter_fleet.foundation.selftest import SelfTestStatus
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.wire.base import WireModel
from winter_fleet.wire.vocabulary import OPEN


class SelfTestCheckView(BaseModel):
    """One check's pass/fail result."""

    name: str
    passed: bool
    detail: str


class SelfTestView(WireModel):
    """A selftest run's current state — ``running`` until every check has resolved, then ``settled``."""

    id: str
    harness: str
    status: Annotated[SelfTestStatus | Unrecognized, OPEN]
    # The run has concluded — no further status move is possible.
    settled: bool
    checks: list[SelfTestCheckView]
    error: str | None = None


UNKNOWN_HARNESS: Final = "urn:blizzard:problem:unknown-harness"


RUNNER_SELFTEST_PROBLEM_TYPES: frozenset[str] = frozenset({UNKNOWN_HARNESS})
