from __future__ import annotations

from typing import Annotated, Final

from winter_fleet.foundation.sweep_passes import SweepPassOutcome
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.wire.base import WireModel
from winter_fleet.wire.vocabulary import OPEN


class TickPassResponse(WireModel):
    started_at: str
    finished_at: str
    outcome: Annotated[SweepPassOutcome | Unrecognized, OPEN]
    error: str | None


TICK_IN_PROGRESS: Final = "urn:blizzard:problem:tick-in-progress"


TICK_PASSES_PROBLEM_TYPES: frozenset[str] = frozenset({TICK_IN_PROGRESS})
