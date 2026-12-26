"""The narrowed reads of what happened, which ``NarrowedReads`` (``src/winter_fleet/hub/scopes/narrowed.py``) holds: a
port type each for the feeds, the change log, usage, analytics and transcripts, over adapters confined to the projects
the request may read. A streamed answer reads through the same port until its last row."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import replace
from datetime import datetime
from typing import Final

from winter_fleet.foundation.event_log import EventLogKind, EventLogSeverity
from winter_fleet.hub.domain.chunk.live_reads import OpenEscalationReads
from winter_fleet.hub.domain.chunk.model import (
    ActivityEntry,
    EscalationOpen,
    EventPosition,
    LoggedActivity,
    OperationalEvent,
    UsageTotal,
)
from winter_fleet.hub.domain.chunk.ports.events import FeedLens, IReadChunkEventsRepository
from winter_fleet.hub.domain.chunk.ports.usage import IReadChunkUsageRepository
from winter_fleet.hub.domain.config.changes import ConfigChange, IReadConfigChanges, RecordKind
from winter_fleet.hub.domain.observability.analytics.operational import (
    ChunkSpendPage,
    DurationStats,
    IReadOperationalAnalytics,
    OperationalCriteria,
    OutcomeStats,
    SpendStats,
)
from winter_fleet.hub.domain.observability.analytics.queries import (
    EventPage,
    EventQueryCriteria,
    IReadAnalyticsEventQueries,
    KeyedCount,
)
from winter_fleet.hub.domain.observability.transcripts import (
    IReadTranscriptSegments,
    SegmentRecordContent,
    SegmentSummary,
)
from winter_fleet.hub.domain.projects.model import ProjectId
from winter_fleet.hub.domain.runners.registration import IReadRunnerRegistry, RecordedPause

#: The kinds whose message, when the hub writes it, is built only from the chunk's own step: its nodes, action, turn,
#: branch or item. Any other's may name a host's directory, a forge, a credential or an unlinked repository.
_TOLD_KINDS: Final[frozenset[EventLogKind]] = frozenset(
    {
        "needs-human",
        "hub-node-unroutable-outcome",
        "hub-action-overran",
        "turn-interrupted",
        "flow-landed",
        "work-item-closed",
    }
)


def _told_message(row: OperationalEvent) -> str:
    """What a caller without the tenant-wide view reads as ``row``'s message. A runner writes its own rows' messages,
    in free text that may name its environments and directories, so none of those is told, whatever the kind."""
    return row.message if row.runner_id is None and row.kind in _TOLD_KINDS else ""


class NarrowedFeedReads:
    """The event and activity feeds of the projects a narrowed request may read. A caller without the tenant-wide view
    gets the rows naming one of those projects' chunks alone, each without its runner, its detail, and any message a
    runner wrote or that may name more than the chunk's own step."""

    def __init__(
        self,
        events: IReadChunkEventsRepository,
        escalations: OpenEscalationReads,
        runners: IReadRunnerRegistry,
        *,
        tenant_view: bool,
    ) -> None:
        self._events = events
        self._escalations = escalations
        self._runners = runners
        self._tenant_view = tenant_view

    def lens(self, project: ProjectId | None) -> FeedLens | None:
        """What ``?project=`` keeps of a feed: the project's chunks' rows and, for a caller with the tenant-wide view,
        those of the runners serving it."""
        if project is None:
            return None
        return FeedLens(project, self._runners.runners_serving(project) if self._tenant_view else frozenset())

    def list_events(
        self,
        *,
        severity: EventLogSeverity | None,
        runner_id: str | None,
        chunk_id: str | None,
        since: datetime | None,
        until: datetime | None,
        kind: str | None,
        before: EventPosition | None,
        limit: int,
        lens: FeedLens | None,
    ) -> list[OperationalEvent]:
        rows = self._events.list_events(
            severity=severity,
            runner_id=runner_id,
            chunk_id=chunk_id,
            since=since,
            until=until,
            kind=kind,
            before=before,
            limit=limit,
            lens=lens,
        )
        if self._tenant_view:
            return rows
        return [replace(row, runner_id=None, detail=None, message=_told_message(row)) for row in rows]

    def open_escalations(self, *, project: ProjectId | None, chunk_id: str | None) -> list[EscalationOpen]:
        """The open escalations; without the tenant-wide view, neither the takeover command nor the detail."""
        rows = self._escalations.list_open_escalations(project=project, chunk_id=chunk_id)
        return rows if self._tenant_view else [replace(row, takeover_command="", detail=None) for row in rows]

    def activity_facts_since(self, since: datetime, *, limit: int, project: ProjectId | None) -> list[ActivityEntry]:
        rows = self._events.activity_facts_since(since, limit=limit, project=project)
        return rows if self._tenant_view else [replace(row, runner_id=None) for row in rows]

    def activity_events_since(self, since: datetime, *, limit: int, lens: FeedLens | None) -> list[LoggedActivity]:
        rows = self._events.activity_events_since(since, limit=limit, lens=lens)
        return rows if self._tenant_view else [replace(row, runner_id=None) for row in rows]

    def pauses_since(self, since: datetime, *, limit: int, lens: FeedLens | None) -> list[RecordedPause]:
        """The pauses of ``lens``'s runners, or of every runner without one; none without the tenant-wide view."""
        if not self._tenant_view:
            return []
        return self._runners.list_pause_facts_since(since, limit=limit, runners=None if lens is None else lens.runners)

    def runner_names(self, runner_ids: Iterable[str | None]) -> Mapping[str, str]:
        """The registered names of the runners a feed's rows name, in one read."""
        return self._runners.names_for(runner_id for runner_id in runner_ids if runner_id is not None)


class NarrowedChangeReads:
    """The change log of the projects a narrowed request may read; a tenant record's change belongs to none."""

    def __init__(self, changes: IReadConfigChanges) -> None:
        self._changes = changes

    def page(
        self,
        *,
        before: int | None,
        limit: int,
        record_kind: RecordKind | None,
        record_key: str | None,
        project_id: ProjectId | None,
    ) -> list[ConfigChange]:
        return self._changes.page(
            before=before, limit=limit, record_kind=record_kind, record_key=record_key, project_id=project_id
        )

    def count(self, *, record_kind: RecordKind | None, record_key: str | None, project_id: ProjectId | None) -> int:
        return self._changes.count(record_kind=record_kind, record_key=record_key, project_id=project_id)


class NarrowedUsageReads:
    """The usage of the chunks of the projects a narrowed request may read."""

    def __init__(self, usage: IReadChunkUsageRepository) -> None:
        self._usage = usage

    def total_since(self, since: datetime, *, until: datetime | None, project: ProjectId | None) -> UsageTotal:
        return self._usage.usage_total_since(since, until=until, project=project)


class NarrowedEventQueries:
    """The transcript events of the projects a narrowed request may read, and their counts."""

    def __init__(self, queries: IReadAnalyticsEventQueries) -> None:
        self._queries = queries

    def events(self, criteria: EventQueryCriteria, *, cursor: str | None = None, limit: int) -> EventPage:
        return self._queries.events(criteria, cursor=cursor, limit=limit)

    def counts_by_file(self, criteria: EventQueryCriteria, *, limit: int | None = None) -> list[KeyedCount]:
        return self._queries.counts_by_file(criteria, limit=limit)

    def counts_by_skill(self, criteria: EventQueryCriteria) -> list[KeyedCount]:
        return self._queries.counts_by_skill(criteria)

    def counts_by_agent_type(self, criteria: EventQueryCriteria) -> list[KeyedCount]:
        return self._queries.counts_by_agent_type(criteria)

    def counts_by_node(self, criteria: EventQueryCriteria) -> list[KeyedCount]:
        return self._queries.counts_by_node(criteria)


class NarrowedOperationalReads:
    """The durations, spend and outcomes of the projects a narrowed request may read."""

    def __init__(self, operational: IReadOperationalAnalytics) -> None:
        self._operational = operational

    def durations_by_node(self, criteria: OperationalCriteria) -> list[DurationStats]:
        return self._operational.durations_by_node(criteria)

    def durations_by_graph(self, criteria: OperationalCriteria) -> list[DurationStats]:
        return self._operational.durations_by_graph(criteria)

    def spend_by_node(self, criteria: OperationalCriteria) -> list[SpendStats]:
        return self._operational.spend_by_node(criteria)

    def spend_by_graph(self, criteria: OperationalCriteria) -> list[SpendStats]:
        return self._operational.spend_by_graph(criteria)

    def spend_by_chunk(self, criteria: OperationalCriteria, *, cursor: str | None = None, limit: int) -> ChunkSpendPage:
        return self._operational.spend_by_chunk(criteria, cursor=cursor, limit=limit)

    def spend_by_model(self, criteria: OperationalCriteria) -> list[SpendStats]:
        return self._operational.spend_by_model(criteria)

    def outcomes_by_node(self, criteria: OperationalCriteria) -> list[OutcomeStats]:
        return self._operational.outcomes_by_node(criteria)


class NarrowedTranscriptReads:
    """The transcript segments of the chunks of the projects a narrowed request may read."""

    def __init__(self, transcripts: IReadTranscriptSegments) -> None:
        self._transcripts = transcripts

    def segments_for_chunk(self, chunk_id: str) -> list[SegmentSummary]:
        return self._transcripts.segments_for_chunk(chunk_id)

    def records_for_segment(self, chunk_id: str, segment_id: str) -> list[SegmentRecordContent]:
        return self._transcripts.records_for_segment(chunk_id, segment_id)
