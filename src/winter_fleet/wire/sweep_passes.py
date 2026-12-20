"""One requested sweep pass's answer — how it ran, once it has finished."""

from __future__ import annotations

from typing import Annotated

from winter_fleet.foundation.sweep_passes import SweepPassOutcome
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.wire.base import WireModel
from winter_fleet.wire.vocabulary import OPEN


class SweepPassResponse(WireModel):
    """A finished sweep pass: when it started and finished on the hub's clock, its outcome, and the fault's message
    when it failed — ``null`` when it completed."""

    started_at: str
    finished_at: str
    outcome: Annotated[SweepPassOutcome | Unrecognized, OPEN]
    error: str | None
