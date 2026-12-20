"""The chunk-events repository seam — the operational event log and the
cross-table activity feed derived from it and the other concepts' own fact tables."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from winter_fleet.foundation.event_log import EventLogSeverity
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.chunk.model import (
    DEFAULT_EVENT_LIST_LIMIT,
    ActivityEntry,
    EventPosition,
    LoggedActivity,
    OperationalEvent,
)
from winter_fleet.hub.domain.kernel.transactions import Transaction
from winter_fleet.hub.domain.projects.model import ProjectId


@domain_model
@dataclass(frozen=True)
class FeedLens:
    """A feed narrowed to ``project``: it keeps a row naming one of the project's chunks, a row naming no chunk
    whose runner is one of ``runners`` (the runners serving the project), and a row naming neither."""

    project: ProjectId
    runners: frozenset[str]


class IReadChunkEventsRepository(Protocol):
    """Read-only chunk-events access."""

    def list_events(
        self,
        *,
        severity: EventLogSeverity | None = None,
        runner_id: str | None = None,
        chunk_id: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        kind: str | None = None,
        before: EventPosition | None = None,
        limit: int = DEFAULT_EVENT_LIST_LIMIT,
        lens: FeedLens | None = None,
    ) -> list[OperationalEvent]:
        """One keyset page of the operational event log, newest first (``recorded_at`` desc, ``id`` desc
        tiebreak), filtered by whichever of ``severity``/``runner_id``/``chunk_id``/``since``/``until``/``kind``/
        ``lens`` is given — ``since`` inclusive, ``until`` exclusive, ``kind`` an exact match — and, when
        ``before`` is given, only the rows strictly older than that position. At most ``limit`` rows: the cap
        keeps the newest, whatever their severity."""
        ...

    def activity_facts_since(
        self, since: datetime, *, limit: int, project: ProjectId | None = None
    ) -> list[ActivityEntry]:
        """Every ``chunk-changed``-shaped activity row across every mapped cause's fact
        table, at or after ``since`` (AC4), of ``project``'s chunks alone when one is named. ``edited`` is deliberately
        unrepresented: a chunk edit writes no fact row — a documented exclusion, not a
        gap. Each source table is read with its own bounded ``ORDER BY … LIMIT``, so this
        returns rows unsorted across sources."""
        ...

    def activity_events_since(
        self, since: datetime, *, limit: int, lens: FeedLens | None = None
    ) -> list[LoggedActivity]:
        """``event_log`` rows for the activity feed's ``event-logged`` half — newest
        first (``recorded_at`` desc, ``id`` desc tiebreak), a deleted chunk's rows
        excluded, narrowed by ``lens`` when given, bounded by ``limit`` after that ordering. A runner-scoped row
        (``chunk_id IS NULL``) is never excluded by the deleted-chunk filter.

        Distinct from :meth:`list_events`: this read also excludes a deleted chunk's rows."""
        ...


class IWriteChunkEventsRepository(IReadChunkEventsRepository, Protocol):
    """Read-write chunk-events access."""

    def record_event(
        self,
        *,
        severity: EventLogSeverity,
        kind: str,
        runner_id: str | None,
        chunk_id: str | None,
        lease_id: str | None,
        node_name: str | None,
        message: str,
        detail: Mapping[str, object] | None,
        at: datetime,
        transaction: Transaction | None = None,
    ) -> int:
        """Append one ``event_log`` row — never mutated once written — in ``transaction`` when given
        (``bzh:transaction-participation``).

        ``chunk_id``/``runner_id`` are ``None`` for a runner-scoped/hub-authored event,
        respectively; ``detail`` is opaque, serialized to JSON text by the store. Returns
        the freshly-written ``event_log.id``."""
        ...


class IEventLogPublisher(Protocol):
    """The live-broadcast half of recording an event — one operation: broadcasting that
    an event was logged, live, to whoever is subscribed."""

    def publish_event_logged(
        self,
        *,
        severity: EventLogSeverity,
        kind: str,
        chunk_id: str | None,
        runner_id: str | None,
        runner_name: str | None = None,
        key: str | None = None,
        project_id: str | None = None,
    ) -> int:
        """Fan out one ``event-logged`` SSE frame; ``runner_name`` and ``project_id`` are omitted from it when
        ``None``."""
        ...
