"""Per-kind SSE frame wire models for the runner's stream, beside the
hub's own vocabulary in :mod:`winter_fleet.wire.sse`; mirrored by the golden corpus's runner scope
at ``contracts/sse/runner/``. Frames are thin id-and-cause notifications, and every model
reuses :class:`~winter_fleet.wire.sse.SseFramePayload`'s present-when-meaningful serialization."""

from __future__ import annotations

from typing import ClassVar

from winter_fleet.foundation.runner_event_types import (
    AskChangeCause,
    EnvironmentChangeCause,
    EscalationChangeCause,
    LeaseChangeCause,
    RunnerEventType,
    TakeoverChangeCause,
)
from winter_fleet.wire.sse import SseFramePayload


class RunnerScopedPayload(SseFramePayload):
    """A frame about one runner's state, naming the runner it belongs to on the host's one stream."""

    runner_id: str


class LeaseChangedPayload(RunnerScopedPayload):
    lease_id: str
    chunk_id: str
    cause: LeaseChangeCause


class AskChangedPayload(RunnerScopedPayload):
    lease_id: str
    chunk_id: str
    question_id: str
    cause: AskChangeCause


class EscalationChangedPayload(RunnerScopedPayload):
    chunk_id: str
    cause: EscalationChangeCause
    lease_id: str | None = None


class TakeoverChangedPayload(RunnerScopedPayload):
    chunk_id: str
    takeover_id: str
    cause: TakeoverChangeCause


class EnvironmentChangedPayload(SseFramePayload):
    chunk_id: str
    environment_id: str
    cause: EnvironmentChangeCause


class FactChangedPayload(RunnerScopedPayload):
    """A hub-bound fact was enqueued or acknowledged: its sequence and kind, and the chunk and lease it concerns —
    each null for a fact that concerns none. A heartbeat is not a fact."""

    seq: int
    kind: str
    chunk_id: str | None
    lease_id: str | None

    _null_when_absent: ClassVar[frozenset[str]] = frozenset({"chunk_id", "lease_id"})


#: Mirrors ``winter_fleet.wire.sse.SSE_FRAME_MODELS``.
RUNNER_SSE_FRAME_MODELS: dict[str, type[SseFramePayload]] = {
    RunnerEventType.LEASE_CHANGED: LeaseChangedPayload,
    RunnerEventType.ASK_CHANGED: AskChangedPayload,
    RunnerEventType.ESCALATION_CHANGED: EscalationChangedPayload,
    RunnerEventType.TAKEOVER_CHANGED: TakeoverChangedPayload,
    RunnerEventType.ENVIRONMENT_CHANGED: EnvironmentChangedPayload,
    RunnerEventType.FACT_CHANGED: FactChangedPayload,
}
