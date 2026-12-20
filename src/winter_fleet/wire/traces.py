"""Fleet-trace operator wire bodies — ``GET /api/traces/status`` and ``POST /api/traces/replay``."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Final, Literal

from pydantic import BaseModel

from winter_fleet.foundation.trace_export.settings import TracingState
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.wire.base import WireModel
from winter_fleet.wire.problem import ProblemDetails, ProblemMembers
from winter_fleet.wire.vocabulary import OPEN


class ReceiverStatus(BaseModel):
    """The runner's span receiver since it started: worker spans accepted into its export pipeline, and
    spans refused — out of step, off allowlist, or over a cap."""

    accepted_spans: int
    dropped_spans: int


class TraceStatusResponse(WireModel):
    """Whether fleet tracing runs and how it is doing. ``endpoint`` is the configured origin only; no exporter
    error text is carried. ``lag_seconds`` is the oldest unexported item's age, ``None`` when nothing waits.
    ``receiver`` is the span-receiver tally, ``None`` where no span receiver runs. ``replay_max_window_seconds`` is the
    widest window one replay request may cover."""

    state: Annotated[TracingState | Unrecognized, OPEN]
    endpoint: str | None
    rejected_setting: str | None
    rejected_value: str | None
    cursor_at: str | None
    lag_seconds: float | None
    last_export_at: str | None
    last_export_span_count: int | None
    last_error_at: str | None
    last_error_message: str | None
    last_error_ongoing: bool
    receiver: ReceiverStatus | None = None
    replay_max_window_seconds: int | None = None


class TraceReplayRequest(BaseModel):
    """The half-open window ``[since, until)`` to tell again — a ``trace-window-skipped`` event's own
    ``since``/``until`` pastes straight in. ``dry_run`` counts what would be told and exports nothing."""

    since: datetime
    until: datetime
    dry_run: bool = False


class TraceReplayResponse(WireModel):
    """What a replay told, or with ``dry_run`` would have told; ``chunks`` counts finished chunks and markers."""

    steps: int
    spans: int
    batches: int
    dry_run: bool
    chunks: int = 0


class TraceReplayFailure(ProblemDetails[Literal["urn:blizzard:problem:trace-replay-failed"]]):
    """The exporter refused or raised: ``steps``, ``spans`` and ``batches`` count what it accepted before the
    replay stopped. ``detail`` is fixed text, never the exporter's own error."""

    steps: int
    spans: int
    batches: int
    chunks: int = 0


class RunnerTraceReplayFailure(ProblemMembers[Literal["urn:blizzard:problem:trace-replay-failed"]]):
    """The exporter refused or raised: ``leases``, ``spans`` and ``batches`` count what it accepted before the
    replay stopped. ``detail`` is fixed text, never the exporter's own error."""

    status: int | None = None
    leases: int
    spans: int
    batches: int


TRACE_REPLAY_FAILED: Final = "urn:blizzard:problem:trace-replay-failed"


TRACE_REPLAY_WINDOW_REFUSED: Final = "urn:blizzard:problem:trace-replay-window-refused"


TRACE_REPLAY_UNAVAILABLE: Final = "urn:blizzard:problem:trace-replay-unavailable"


class TraceReplayWindowRefusedProblem(ProblemDetails[Literal["urn:blizzard:problem:trace-replay-window-refused"]]):
    """The replay window is inverted, too wide, or reaches past now."""


class TraceReplayUnavailableProblem(ProblemDetails[Literal["urn:blizzard:problem:trace-replay-unavailable"]]):
    """Tracing is off, so a replay that must export cannot run."""


TRACES_PROBLEM_TYPES: frozenset[str] = frozenset(
    {TRACE_REPLAY_FAILED, TRACE_REPLAY_WINDOW_REFUSED, TRACE_REPLAY_UNAVAILABLE}
)
