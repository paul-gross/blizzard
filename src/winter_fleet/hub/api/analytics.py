"""Analytics operator-plane routes: a forced re-derive, the read-only
events/counts surfaces over the derived projection, and the operational
datasets over facts the hub already holds. Reads gate on
:attr:`~winter_fleet.hub.auth.permissions.Permission.TRANSCRIPT_READ`; ``/re-derive`` alone on the mutating
:attr:`~winter_fleet.hub.auth.permissions.Permission.ANALYTICS_ADMIN`, per-route. Operator-plane,
never ``/api/fleet/...``."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import datetime
from functools import partial
from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response, StreamingResponse

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.instants import as_utc, iso_utc
from winter_fleet.foundation.roles import dto
from winter_fleet.hub.api import problems, problems_runners
from winter_fleet.hub.api.access import RequestAccess, anywhere, gate
from winter_fleet.hub.api.auth import reject_runner_principal
from winter_fleet.hub.api.auth_session import tenant_bound
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.api.project_params import QueryProject
from winter_fleet.hub.api.work_source_params import QuerySource
from winter_fleet.hub.auth.reach import TENANT, AllProjects, Project
from winter_fleet.hub.domain.kernel.pagination import MalformedCursor
from winter_fleet.hub.domain.observability.analytics.derivation import (
    EventDerivationService,
    ReDeriveScope,
    ReDeriveScopeRefused,
)
from winter_fleet.hub.domain.observability.analytics.extraction import read_version
from winter_fleet.hub.domain.observability.analytics.operational import (
    DurationStats,
    IReadOperationalAnalytics,
    OperationalCriteria,
    OutcomeStats,
    SpendStats,
    fold_durations_by_name,
    fold_outcomes_by_name,
    fold_spend_by_name,
)
from winter_fleet.hub.domain.observability.analytics.queries import (
    EventPage,
    EventQueryCriteria,
    IReadAnalyticsEventQueries,
    KeyedCount,
    QueriedEvent,
    fold_counts_by_name,
)
from winter_fleet.hub.domain.projects.model import ProjectId
from winter_fleet.wire.analytics import (
    AnalyticsChunkSpendResponse,
    AnalyticsChunkSpendView,
    AnalyticsCountsResponse,
    AnalyticsCountView,
    AnalyticsDurationsResponse,
    AnalyticsDurationView,
    AnalyticsEventsResponse,
    AnalyticsEventView,
    AnalyticsOutcomesResponse,
    AnalyticsOutcomeView,
    AnalyticsSpendResponse,
    AnalyticsSpendView,
    ReDeriveRequest,
    ReDeriveResponse,
)

router = APIRouter(
    prefix="/api/analytics", tags=["analytics"], dependencies=[Depends(reject_runner_principal), Depends(tenant_bound)]
)

#: The gate of every read: ``transcript:read`` anywhere, narrowed by :func:`readable_project`.
_TRANSCRIPT_READER = gate(Permission.TRANSCRIPT_READ, at=anywhere)

#: Default internal page size for the NDJSON stream — never the whole result set at once.
_STREAM_BATCH_SIZE = 500


@router.post("/re-derive", response_model=ReDeriveResponse, dependencies=[Depends(gate(Permission.ANALYTICS_ADMIN))])
@inject_sync
def re_derive(request: ReDeriveRequest, derivation: FromDishka[EventDerivationService]) -> ReDeriveResponse:
    """A segment scope forces that one visible segment regardless of its candidacy; a chunk
    or all scope derives up to ``limit`` of that scope's current candidates and reports how
    many remain, so the caller drives to convergence with repeated calls."""
    try:
        scope = ReDeriveScope.of(segment_id=request.segment_id, chunk_id=request.chunk_id)
    except ReDeriveScopeRefused as exc:
        raise ProblemHTTPException(partial(problems_runners.re_derive_scope_refused_problem, exc)) from exc
    outcome = derivation.re_derive(scope, limit=request.limit)
    return ReDeriveResponse(derived=outcome.derived, remaining=outcome.remaining, not_visible=outcome.not_visible)


def readable_project(access: RequestAccess, project: QueryProject = None) -> ProjectId | None:
    """The project ``?project=`` narrows a transcript read to, once ``transcript:read`` counts there: a caller holding
    it across the tenant reads any project or the whole tenant; any other names a project it holds it in — one it
    does not reach answers as a project the tenant does not hold — since a read with no project covers the tenant."""
    verb = Permission.TRANSCRIPT_READ
    if isinstance(access.where(verb), AllProjects):
        return project
    if project is None:
        access.require(verb, TENANT)
        return None
    access.require(verb, Project(project), not_found=partial(problems.unknown_query_project_problem, project))
    return project


#: ``?project=`` as :func:`readable_project` admits it.
ReadableProject = Annotated[ProjectId | None, Depends(readable_project)]


# --- read-only events/counts --------------------------------------

# A count omits the query param for a field its own scope already pins, and the one that
# would select a single group rather than narrow the count; each route states which.


@dto
@dataclass(frozen=True)
class NormalizedScope:
    """The four shared filter fields, UTC-normalized — what every route's own criteria
    type builds from."""

    graph_id: str | None
    source: str | None
    since: datetime | None
    until: datetime | None
    project: ProjectId | None = None


@dto
@dataclass(frozen=True)
class ScopeFilters:
    """The filter block every analytics route exposes — which work the read covers and
    over which window. A route wanting the derived-event projection's
    own ``extractor_version`` composes :class:`EventScopeFilters` on top. Mints only
    :meth:`normalized`, not either family's own domain-criteria type."""

    graph_id: str | None
    source: str | None
    since: datetime | None
    until: datetime | None
    # The project lens: a read names one project or, with ``None``, covers the whole tenant.
    project: ProjectId | None = None

    @classmethod
    def of(
        cls,
        graph_id: Annotated[str | None, Query()] = None,
        source: QuerySource = None,
        since: Annotated[datetime | None, Query()] = None,
        until: Annotated[datetime | None, Query()] = None,
        project: ReadableProject = None,
    ) -> ScopeFilters:
        return cls(graph_id, source, since, until, project)

    def normalized(self) -> NormalizedScope:
        return NormalizedScope(
            graph_id=self.graph_id,
            source=self.source,
            since=as_utc(self.since) if self.since is not None else None,
            until=as_utc(self.until) if self.until is not None else None,
            project=self.project,
        )


def operational_criteria(scope: ScopeFilters) -> OperationalCriteria:
    """The operational criteria :meth:`ScopeFilters.normalized` reads as."""
    n = scope.normalized()
    return OperationalCriteria(graph_id=n.graph_id, source=n.source, project=n.project, since=n.since, until=n.until)


@dto
@dataclass(frozen=True)
class OperationalScopeFilters:
    """:class:`ScopeFilters` plus the usage-recorded provenance dimensions — the operational
    routes' query parameters, flat."""

    scope: ScopeFilters
    model: str | None
    harness_id: str | None
    harness_version: str | None
    effort: str | None

    @classmethod
    def of(
        cls,
        graph_id: Annotated[str | None, Query()] = None,
        source: QuerySource = None,
        since: Annotated[datetime | None, Query()] = None,
        until: Annotated[datetime | None, Query()] = None,
        harness_id: Annotated[str | None, Query()] = None,
        harness_version: Annotated[str | None, Query()] = None,
        model: Annotated[str | None, Query()] = None,
        effort: Annotated[str | None, Query()] = None,
        project: ReadableProject = None,
    ) -> OperationalScopeFilters:
        return cls(ScopeFilters(graph_id, source, since, until, project), model, harness_id, harness_version, effort)

    @property
    def criteria(self) -> OperationalCriteria:
        return replace(
            operational_criteria(self.scope),
            model=self.model,
            harness_id=self.harness_id,
            harness_version=self.harness_version,
            effort=self.effort,
        )


@dto
@dataclass(frozen=True)
class EventScopeFilters:
    """:class:`ScopeFilters` plus ``extractor_version`` and four provenance dimensions —
    used by the derived-event projection. Declares its query parameters flat."""

    scope: ScopeFilters
    extractor_version: str | None
    harness_id: str | None
    harness_version: str | None
    model: str | None
    effort: str | None

    @classmethod
    def of(
        cls,
        graph_id: Annotated[str | None, Query()] = None,
        source: QuerySource = None,
        since: Annotated[datetime | None, Query()] = None,
        until: Annotated[datetime | None, Query()] = None,
        extractor_version: Annotated[str | None, Query()] = None,
        harness_id: Annotated[str | None, Query()] = None,
        harness_version: Annotated[str | None, Query()] = None,
        model: Annotated[str | None, Query()] = None,
        effort: Annotated[str | None, Query()] = None,
        project: ReadableProject = None,
    ) -> EventScopeFilters:
        return cls(
            ScopeFilters(graph_id, source, since, until, project),
            extractor_version,
            harness_id,
            harness_version,
            model,
            effort,
        )

    @property
    def criteria(self) -> EventQueryCriteria:
        """The derived-event routes' shared reading of these filters, with no narrowing filter
        named; a route narrows it by ``dataclasses.replace`` with exactly the filters it exposes."""
        normalized = self.scope.normalized()
        return EventQueryCriteria(
            extractor_version=read_version(self.extractor_version),
            graph_id=normalized.graph_id,
            source=normalized.source,
            project=normalized.project,
            since=normalized.since,
            until=normalized.until,
            harness_id=self.harness_id,
            harness_version=self.harness_version,
            model=self.model,
            effort=self.effort,
        )


@dto
@dataclass(frozen=True)
class EventFilters:
    """Every filter this API owes, for a route that pins none of them: the shared scope
    plus the four that narrow by an event's own shape."""

    scope: EventScopeFilters
    kind: str | None
    tool: str | None
    subject_prefix: str | None
    node_id: str | None

    @classmethod
    def of(
        cls,
        scope: Annotated[EventScopeFilters, Depends(EventScopeFilters.of)],
        kind: Annotated[str | None, Query()] = None,
        tool: Annotated[str | None, Query()] = None,
        subject_prefix: Annotated[str | None, Query()] = None,
        node_id: Annotated[str | None, Query()] = None,
    ) -> EventFilters:
        return cls(scope, kind, tool, subject_prefix, node_id)

    @property
    def criteria(self) -> EventQueryCriteria:
        return replace(
            self.scope.criteria,
            kind=self.kind,
            tool=self.tool,
            subject_prefix=self.subject_prefix,
            node_id=self.node_id,
        )


def _event_json(record: QueriedEvent) -> str:
    """One event serialized as :class:`AnalyticsEventView`, its ``payload`` spliced in as the stored JSON text
    verbatim — never decoded, so the wire carries the stored bytes. JSON-equal to dumping the decoded form."""
    head = _event_view(record).model_dump_json(exclude={"payload"})
    return f'{head[:-1]},"payload":{record.payload}}}'


def _event_view(record: QueriedEvent) -> AnalyticsEventView:
    """Every field but ``payload``, which :func:`_event_json` splices in undecoded."""
    return AnalyticsEventView(
        id=record.id,
        kind=record.kind,
        subject=record.subject,
        tool=record.tool,
        payload={},
        chunk_id=record.chunk_id,
        node_id=record.node_id,
        epoch=record.epoch,
        spawn_generation=record.spawn_generation,
        graph_id=record.graph_id,
        depth=record.depth,
        agent_type=record.agent_type,
        occurred_at=iso_utc(record.occurred_at) if record.occurred_at is not None else None,
        harness_id=record.harness_id,
        harness_version=record.harness_version,
        model=record.model,
        effort=record.effort,
    )


def ndjson_lines(
    queries: IReadAnalyticsEventQueries, criteria: EventQueryCriteria, *, batch_size: int = _STREAM_BATCH_SIZE
) -> Iterator[bytes]:
    """One line per matching event, read a batch at a time and carrying each batch's
    cursor into the next. ``batch_size`` is that internal page size, never a client's."""
    # A read failing mid-stream truncates the body: there is no terminator line to omit,
    # because a truncated HTTP body is already distinguishable from a complete one.
    cursor: str | None = None
    while True:
        page = queries.events(criteria, cursor=cursor, limit=batch_size)
        for record in page.events:
            yield (_event_json(record) + "\n").encode()
        if page.next_cursor is None:
            return
        cursor = page.next_cursor


def _events_response(page: EventPage) -> Response:
    """An :class:`AnalyticsEventsResponse` body built as text, so each payload passes through undecoded."""
    events = ",".join(_event_json(e) for e in page.events)
    return Response(
        content=f'{{"events":[{events}],"next_cursor":{json.dumps(page.next_cursor)}}}', media_type="application/json"
    )


def counts_response(rows: list[KeyedCount]) -> AnalyticsCountsResponse:
    """Shared with the fleet router's own analytics reads, not this
    module's alone."""
    return AnalyticsCountsResponse(
        counts=[
            AnalyticsCountView(key=row.key, count=row.count, graph_name=row.graph_name, node_name=row.node_name)
            for row in rows
        ]
    )


@router.get("/events", response_model=AnalyticsEventsResponse, dependencies=[Depends(_TRANSCRIPT_READER)])
@inject_sync
def list_events(
    queries: FromDishka[IReadAnalyticsEventQueries],
    filters: Annotated[EventFilters, Depends(EventFilters.of)],
    cursor: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
) -> Response:
    """A bounded, keyset-paginated page of events, every filter combinable, defaulting
    to the current extractor version — a caller wanting an older one names it, since
    mixing versions would double-count the same occurrence."""
    try:
        page = queries.events(filters.criteria, cursor=cursor, limit=limit)
    except MalformedCursor as exc:
        raise ProblemHTTPException(partial(problems.malformed_cursor_problem, exc)) from exc
    return _events_response(page)


@router.get(
    "/events/ndjson",
    dependencies=[Depends(_TRANSCRIPT_READER)],
    # Declared, not defaulted: FastAPI's default 200 for a `StreamingResponse` would
    # claim `application/json` in the spec the TS client is generated from.
    response_class=StreamingResponse,
    response_model=None,
    responses={200: {"content": {"application/x-ndjson": {"schema": {"type": "string"}}}}},
)
@inject_sync
def stream_events(
    queries: FromDishka[IReadAnalyticsEventQueries],
    filters: Annotated[EventFilters, Depends(EventFilters.of)],
) -> StreamingResponse:
    """Every event matching the same filters as the paginated events endpoint, streamed
    one JSON object per line in the same order — the bulk-export encoding. Internally
    paginated so an arbitrarily large result set never loads into memory at once, unlike
    the single-page JSON response."""
    return StreamingResponse(ndjson_lines(queries, filters.criteria), media_type="application/x-ndjson")


@router.get("/counts/files", response_model=AnalyticsCountsResponse, dependencies=[Depends(_TRANSCRIPT_READER)])
@inject_sync
def counts_by_file(
    queries: FromDishka[IReadAnalyticsEventQueries],
    scope: Annotated[EventScopeFilters, Depends(EventScopeFilters.of)],
    tool: Annotated[str | None, Query()] = None,
    subject_prefix: Annotated[str | None, Query()] = None,
    node_id: Annotated[str | None, Query()] = None,
    limit: Annotated[int | None, Query(ge=1)] = None,
) -> AnalyticsCountsResponse:
    """Occurrence counts by file path among ``file_read`` events, honoring every other
    filter. ``kind`` is not offered: this count fixes it to ``file_read``. ``limit`` opts
    into the top N by count. Omitted, every path returns, since the complete distribution is the default answer:
    one aggregated row per distinct path in the filtered set, so its size tracks paths read, not events."""
    criteria = replace(scope.criteria, tool=tool, subject_prefix=subject_prefix, node_id=node_id)
    return counts_response(queries.counts_by_file(criteria, limit=limit))


@router.get(
    "/counts/skills",
    response_model=AnalyticsCountsResponse,
    dependencies=[Depends(_TRANSCRIPT_READER)],
)
@inject_sync
def counts_by_skill(
    queries: FromDishka[IReadAnalyticsEventQueries],
    scope: Annotated[EventScopeFilters, Depends(EventScopeFilters.of)],
    node_id: Annotated[str | None, Query()] = None,
) -> AnalyticsCountsResponse:
    """Occurrence counts by skill name among ``skill_invocation`` events, honoring every
    other filter. ``kind`` is not offered (this count fixes it), nor ``tool`` (that kind
    always records ``Skill``), nor ``subject_prefix`` — a skill name is a flat name, so a
    prefix of one narrows nothing a caller could not name outright."""
    return counts_response(queries.counts_by_skill(replace(scope.criteria, node_id=node_id)))


@router.get(
    "/counts/agent-types",
    response_model=AnalyticsCountsResponse,
    dependencies=[Depends(_TRANSCRIPT_READER)],
)
@inject_sync
def counts_by_agent_type(
    queries: FromDishka[IReadAnalyticsEventQueries],
    filters: Annotated[EventFilters, Depends(EventFilters.of)],
) -> AnalyticsCountsResponse:
    """Occurrence counts by the enclosing sidechain's agent type, across every kind
    matching the filters — how much activity happened under which agent type, not
    narrowed to spawn events alone. Filter ``kind=agent_spawn`` on the raw events
    endpoint instead for counts of spawns by the type each one spawned."""
    return counts_response(queries.counts_by_agent_type(filters.criteria))


@router.get("/counts/nodes", response_model=AnalyticsCountsResponse, dependencies=[Depends(_TRANSCRIPT_READER)])
@inject_sync
def counts_by_node(
    queries: FromDishka[IReadAnalyticsEventQueries],
    scope: Annotated[EventScopeFilters, Depends(EventScopeFilters.of)],
    kind: Annotated[str | None, Query()] = None,
    tool: Annotated[str | None, Query()] = None,
    subject_prefix: Annotated[str | None, Query()] = None,
    by_name: Annotated[bool, Query()] = False,
) -> AnalyticsCountsResponse:
    """Occurrence counts by node id, across every kind matching the filters.
    ``node_id`` is not offered: it would select a single group, not narrow the count.
    ``by_name`` folds the per-mint rows into one per ``<graph_name>/<node_name>``."""
    criteria = replace(scope.criteria, kind=kind, tool=tool, subject_prefix=subject_prefix)
    rows = queries.counts_by_node(criteria)
    return counts_response(named_counts(rows, by_name))


# --- operational datasets: durations, spend, outcomes -----------


def named_durations(stats: list[DurationStats], by_name: bool) -> list[DurationStats]:
    return fold_durations_by_name(stats) if by_name else stats


def _durations_response(stats: list[DurationStats]) -> AnalyticsDurationsResponse:
    return AnalyticsDurationsResponse(
        durations=[
            AnalyticsDurationView(
                key=s.key,
                completed_steps=s.completed_steps,
                total_seconds=s.total_seconds,
                avg_seconds=s.avg_seconds,
                graph_name=s.graph_name,
                node_name=s.node_name,
            )
            for s in stats
        ]
    )


@router.get(
    "/durations/nodes",
    response_model=AnalyticsDurationsResponse,
    dependencies=[Depends(_TRANSCRIPT_READER)],
)
@inject_sync
def durations_by_node(
    operational: FromDishka[IReadOperationalAnalytics],
    scope: Annotated[OperationalScopeFilters, Depends(OperationalScopeFilters.of)],
    by_name: Annotated[bool, Query()] = False,
) -> AnalyticsDurationsResponse:
    """Completed-step duration rollups grouped by node — see
    ``AnalyticsDurationView`` for the wall-clock semantics. Complete history unless filtered, so the read's cost
    grows with the history it covers. ``by_name`` folds the per-mint rows into one per
    ``<graph_name>/<node_name>``."""
    return _durations_response(named_durations(operational.durations_by_node(scope.criteria), by_name))


@router.get(
    "/durations/graphs",
    response_model=AnalyticsDurationsResponse,
    dependencies=[Depends(_TRANSCRIPT_READER)],
)
@inject_sync
def durations_by_graph(
    operational: FromDishka[IReadOperationalAnalytics],
    scope: Annotated[OperationalScopeFilters, Depends(OperationalScopeFilters.of)],
    by_name: Annotated[bool, Query()] = False,
) -> AnalyticsDurationsResponse:
    """The same rollup grouped by the graph the step happened in — the transition's
    own ``graph_id``, never the chunk's current pin. Complete history unless filtered, so the read's cost grows with
    the history it covers. ``by_name`` folds the per-mint rows into one per graph name."""
    return _durations_response(named_durations(operational.durations_by_graph(scope.criteria), by_name))


def spend_response(stats: list[SpendStats]) -> AnalyticsSpendResponse:
    """Shared with the fleet router's own analytics reads, not this
    module's alone."""
    return AnalyticsSpendResponse(
        spend=[
            AnalyticsSpendView(
                key=s.key,
                input_tokens=s.total.input_tokens,
                output_tokens=s.total.output_tokens,
                cache_read_tokens=s.total.cache_read_tokens,
                cache_create_tokens=s.total.cache_create_tokens,
                cost_usd=s.total.cost_usd,
                cost_partial=s.total.cost_partial,
                estimated_cost_usd=s.total.estimated_cost_usd,
                graph_name=s.graph_name,
                node_name=s.node_name,
            )
            for s in stats
        ]
    )


def named_counts(rows: list[KeyedCount], by_name: bool) -> list[KeyedCount]:
    return fold_counts_by_name(rows) if by_name else rows


def named_spend(stats: list[SpendStats], by_name: bool) -> list[SpendStats]:
    return fold_spend_by_name(stats) if by_name else stats


@router.get("/spend/nodes", response_model=AnalyticsSpendResponse, dependencies=[Depends(_TRANSCRIPT_READER)])
@inject_sync
def spend_by_node(
    operational: FromDishka[IReadOperationalAnalytics],
    scope: Annotated[OperationalScopeFilters, Depends(OperationalScopeFilters.of)],
    by_name: Annotated[bool, Query()] = False,
) -> AnalyticsSpendResponse:
    """Usage/cost rollups grouped by node — the same lower-bound + PARTIAL contract
    ``GET /api/spend`` publishes. ``by_name`` folds the per-mint rows into one per
    ``<graph_name>/<node_name>``."""
    return spend_response(named_spend(operational.spend_by_node(scope.criteria), by_name))


@router.get("/spend/graphs", response_model=AnalyticsSpendResponse, dependencies=[Depends(_TRANSCRIPT_READER)])
@inject_sync
def spend_by_graph(
    operational: FromDishka[IReadOperationalAnalytics],
    scope: Annotated[OperationalScopeFilters, Depends(OperationalScopeFilters.of)],
    by_name: Annotated[bool, Query()] = False,
) -> AnalyticsSpendResponse:
    """The same rollup grouped by each usage fact's chunk's *current* graph pin — a
    chunk that migrated attributes every usage fact it ever recorded to where it lives
    today. ``by_name`` folds the per-mint rows into one per graph name."""
    return spend_response(named_spend(operational.spend_by_graph(scope.criteria), by_name))


@router.get("/spend/models", response_model=AnalyticsSpendResponse, dependencies=[Depends(_TRANSCRIPT_READER)])
@inject_sync
def spend_by_model(
    operational: FromDishka[IReadOperationalAnalytics],
    scope: Annotated[OperationalScopeFilters, Depends(OperationalScopeFilters.of)],
) -> AnalyticsSpendResponse:
    """The same rollup grouped by the model each usage fact recorded."""
    return spend_response(operational.spend_by_model(scope.criteria))


def _chunk_spend_view(record: SpendStats) -> AnalyticsChunkSpendView:
    return AnalyticsChunkSpendView(
        chunk_id=record.key,
        input_tokens=record.total.input_tokens,
        output_tokens=record.total.output_tokens,
        cache_read_tokens=record.total.cache_read_tokens,
        cache_create_tokens=record.total.cache_create_tokens,
        cost_usd=record.total.cost_usd,
        cost_partial=record.total.cost_partial,
        estimated_cost_usd=record.total.estimated_cost_usd,
    )


def chunk_spend_ndjson_lines(
    operational: IReadOperationalAnalytics,
    criteria: OperationalCriteria,
    *,
    batch_size: int = _STREAM_BATCH_SIZE,
) -> Iterator[bytes]:
    """One line per chunk's spend rollup, read a batch at a time and carrying each
    batch's cursor into the next — the per-chunk spend dataset's bulk-export encoding,
    mirroring :func:`ndjson_lines`."""
    cursor: str | None = None
    while True:
        page = operational.spend_by_chunk(criteria, cursor=cursor, limit=batch_size)
        for record in page.records:
            yield (_chunk_spend_view(record).model_dump_json() + "\n").encode()
        if page.next_cursor is None:
            return
        cursor = page.next_cursor


@router.get(
    "/spend/chunks",
    response_model=AnalyticsChunkSpendResponse,
    dependencies=[Depends(_TRANSCRIPT_READER)],
)
@inject_sync
def spend_by_chunk(
    operational: FromDishka[IReadOperationalAnalytics],
    scope: Annotated[OperationalScopeFilters, Depends(OperationalScopeFilters.of)],
    cursor: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
) -> AnalyticsChunkSpendResponse:
    """A bounded, keyset-paginated page of per-chunk spend rollups — unbounded in a
    wide window, unlike the per-node/per-graph groupings, so this takes a cursor rather
    than a single envelope."""
    try:
        page = operational.spend_by_chunk(scope.criteria, cursor=cursor, limit=limit)
    except MalformedCursor as exc:
        raise ProblemHTTPException(partial(problems.malformed_cursor_problem, exc)) from exc
    return AnalyticsChunkSpendResponse(spend=[_chunk_spend_view(r) for r in page.records], next_cursor=page.next_cursor)


@router.get(
    "/spend/chunks/ndjson",
    dependencies=[Depends(_TRANSCRIPT_READER)],
    # Declared, not defaulted: FastAPI's default 200 for a `StreamingResponse` would
    # claim `application/json` in the spec the TS client is generated from.
    response_class=StreamingResponse,
    response_model=None,
    responses={200: {"content": {"application/x-ndjson": {"schema": {"type": "string"}}}}},
)
@inject_sync
def stream_chunk_spend(
    operational: FromDishka[IReadOperationalAnalytics],
    scope: Annotated[OperationalScopeFilters, Depends(OperationalScopeFilters.of)],
) -> StreamingResponse:
    """Every chunk's spend rollup matching the same filters as the paginated route,
    streamed one JSON object per line in the same order."""
    return StreamingResponse(
        chunk_spend_ndjson_lines(operational, scope.criteria),
        media_type="application/x-ndjson",
    )


def _outcomes_response(stats: list[OutcomeStats]) -> AnalyticsOutcomesResponse:
    return AnalyticsOutcomesResponse(
        outcomes=[
            AnalyticsOutcomeView(
                node_id=s.node_id,
                choice_counts=s.choice_counts,
                attempt_failures=s.attempt_failures,
                graph_name=s.graph_name,
                node_name=s.node_name,
            )
            for s in stats
        ]
    )


@router.get(
    "/outcomes/nodes",
    response_model=AnalyticsOutcomesResponse,
    dependencies=[Depends(_TRANSCRIPT_READER)],
)
@inject_sync
def outcomes_by_node(
    operational: FromDishka[IReadOperationalAnalytics],
    scope: Annotated[OperationalScopeFilters, Depends(OperationalScopeFilters.of)],
    by_name: Annotated[bool, Query()] = False,
) -> AnalyticsOutcomesResponse:
    """Judged-choice distribution and attempt-failure counts grouped by node —
    a judged failure edge and a retry-consuming attempt failure reported separately,
    never blended into one rate. A delivery kick-back (``chunk_bounces``) counts as
    neither. Complete history unless filtered, so the read's cost grows with the history it covers.
    ``by_name`` folds the per-mint rows into one per ``<graph_name>/<node_name>``."""
    stats = operational.outcomes_by_node(scope.criteria)
    return _outcomes_response(fold_outcomes_by_name(stats) if by_name else stats)
