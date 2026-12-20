"""Operational event-log wire bodies — the ``GET /api/events`` read.

A typed record of the operationally-significant things that happen to
runners and workers, with the currently-open escalations projected into the same feed as
one more event kind. A projected escalation row carries a **negative** ``id``: its escalation's own stored id, negated,
stable for as long as the escalation is open.
"""

from __future__ import annotations

from typing import Annotated, Any

from winter_fleet.foundation.event_log import EventLogSeverity
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.wire.base import WireModel
from winter_fleet.wire.vocabulary import OPEN


class EventView(WireModel):
    """One operational event on the wire — a recorded event or a projected open
    escalation. ``chunk_id``/``lease_id``/``node_name`` are absent for a runner-scoped
    event; ``runner_id`` and ``runner_name`` are absent for a projected escalation (``null``,
    never ``""``); ``detail`` is the event-specific JSON payload."""

    id: int
    recorded_at: str  # iso-utc
    severity: Annotated[EventLogSeverity | Unrecognized, OPEN]
    kind: str
    runner_id: str | None = None
    runner_name: str | None = None
    chunk_id: str | None = None
    lease_id: str | None = None
    node_name: str | None = None
    message: str
    detail: dict[str, Any] | None = None


class EventsResponse(WireModel):
    """One page of the operational event feed, newest first. ``next_cursor`` is the ``cursor`` of the next, older
    page; it is null on the last page."""

    events: list[EventView] = []
    next_cursor: str | None = None
