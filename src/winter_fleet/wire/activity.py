"""The activity feed wire models — one activity entry and the bounded feed response."""

from __future__ import annotations

from typing import Annotated

from winter_fleet.foundation.event_log import EventLogSeverity
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.wire.base import WireModel
from winter_fleet.wire.vocabulary import OPEN


class ActivityView(WireModel):
    """One activity-feed row on the wire — present-when-meaningful: a field its source
    doesn't fill is absent, never a placeholder ``None``-as-a-present-field. ``type`` is
    one of ``"chunk-changed"`` / ``"event-logged"`` / ``"runner-changed"``; ``key`` is the
    identity of the underlying fact, never a stable frame id."""

    type: str
    key: str
    at: str  # iso-utc
    # chunk-changed
    chunk_id: str | None = None
    status: str | None = None
    prev_status: str | None = None
    node: str | None = None
    prev_node: str | None = None
    transition_from: str | None = None
    transition_to: str | None = None
    runner_id: str | None = None
    # The runner's latest registered name beside its id, on any row carrying one.
    runner_name: str | None = None
    cause: str | None = None
    graph_id: str | None = None
    # event-logged
    severity: Annotated[EventLogSeverity | Unrecognized, OPEN] | None = None
    kind: str | None = None
    # runner-changed
    by: str | None = None
    reason: str | None = None


class ActivityResponse(WireModel):
    """The activity feed, newest-first (bounded)."""

    activity: list[ActivityView] = []
