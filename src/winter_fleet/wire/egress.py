"""Fact-egress operator wire bodies — ``GET /api/egress/status``, ``POST /api/egress/reset`` and
``POST /api/egress/backfill``."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Final, Literal

from pydantic import BaseModel

from winter_fleet.foundation.egress_reset import EgressResetDirection
from winter_fleet.foundation.egress_state import EgressState
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.wire.problem import ProblemDetails
from winter_fleet.wire.vocabulary import OPEN


class EgressDatasetStatus(BaseModel):
    """One configured dataset: ``cursor_at`` is its position in time, ``None`` before its first pass;
    ``lag_seconds`` is the oldest waiting row's age, ``None`` when nothing waits."""

    name: str
    cursor_at: str | None
    lag_seconds: float | None


class EgressStatusResponse(BaseModel):
    """Whether the fact export runs and how it is doing. ``directory`` and ``format`` are set whenever a directory
    is configured; a ``rejected`` export names the setting and value. ``last_pass_*`` is the newest cursor row of any
    dataset, ``last_file`` the last data file written (never a manifest). ``free_bytes`` is ``None`` when the export
    is not on or the directory cannot be read. ``backfill_max_window_seconds`` is the widest window one backfill
    may write."""

    state: Annotated[EgressState | Unrecognized, OPEN]
    rejected_setting: str | None
    rejected_value: str | None
    directory: str | None
    format: str | None
    datasets: list[EgressDatasetStatus]
    last_pass_at: str | None
    last_pass_dataset: str | None
    last_pass_row_count: int | None
    last_file: str | None
    last_error_at: str | None
    last_error_message: str | None
    last_error_ongoing: bool
    free_bytes: int | None
    min_free_bytes: int | None
    backfill_max_window_seconds: int


class EgressResetRequest(BaseModel):
    """Move ``dataset``'s cursor to ``to``, an instant not in the future: forward skips the window between, back
    repeats it."""

    dataset: str
    to: datetime


class EgressResetResponse(BaseModel):
    """Where the cursor stood (``None`` before the dataset's first pass), where it stands now, and whether the
    window between was ``skipped`` or ``repeated``."""

    dataset: str
    from_at: str | None
    to_at: str
    direction: Annotated[EgressResetDirection | Unrecognized, OPEN]


class EgressBackfillRequest(BaseModel):
    """The half-open window ``[since, until)`` to write again, for one ``dataset`` or all configured.
    ``dry_run`` counts what would be written and writes nothing."""

    since: datetime
    until: datetime
    dataset: str | None = None
    dry_run: bool = False


class EgressBackfillCount(BaseModel):
    """One dataset's rows and data files — written, or with ``dry_run`` that would be."""

    dataset: str
    rows: int
    files: int


class EgressBackfillResponse(BaseModel):
    """What a backfill wrote, or with ``dry_run`` would have written, per dataset."""

    dry_run: bool
    datasets: list[EgressBackfillCount]


class EgressBackfillFailure(ProblemDetails[Literal["urn:blizzard:problem:egress-backfill-failed"]]):
    """The writer refused or raised: ``datasets`` count what was committed before the backfill stopped, and
    ``cause`` names why, as the live export's own failure events do."""

    cause: str
    datasets: list[EgressBackfillCount]


EGRESS_BACKFILL_FAILED: Final = "urn:blizzard:problem:egress-backfill-failed"


EGRESS_RESET_REFUSED: Final = "urn:blizzard:problem:egress-reset-refused"


EGRESS_RESET_UNAVAILABLE: Final = "urn:blizzard:problem:egress-reset-unavailable"


EGRESS_BACKFILL_WINDOW_REFUSED: Final = "urn:blizzard:problem:egress-backfill-window-refused"


EGRESS_BACKFILL_UNAVAILABLE: Final = "urn:blizzard:problem:egress-backfill-unavailable"


class EgressResetRefusedProblem(ProblemDetails[Literal["urn:blizzard:problem:egress-reset-refused"]]):
    """The dataset is unconfigured or the instant is in the future."""


class EgressResetUnavailableProblem(ProblemDetails[Literal["urn:blizzard:problem:egress-reset-unavailable"]]):
    """The export is off or rejected, so a cursor cannot be reset."""


class EgressBackfillWindowRefusedProblem(
    ProblemDetails[Literal["urn:blizzard:problem:egress-backfill-window-refused"]]
):
    """The backfill window is inverted, too wide, or reaches past now, or the dataset is unknown."""


class EgressBackfillUnavailableProblem(ProblemDetails[Literal["urn:blizzard:problem:egress-backfill-unavailable"]]):
    """The export is off or rejected, so a wet backfill cannot run."""


EGRESS_PROBLEM_TYPES: frozenset[str] = frozenset(
    {
        EGRESS_BACKFILL_FAILED,
        EGRESS_RESET_REFUSED,
        EGRESS_RESET_UNAVAILABLE,
        EGRESS_BACKFILL_WINDOW_REFUSED,
        EGRESS_BACKFILL_UNAVAILABLE,
    }
)
