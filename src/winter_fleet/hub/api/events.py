"""The hub live-event stream — ``GET /api/events/stream`` (SSE), excluded from the OpenAPI schema.

A subscriber registers with its tenant's :class:`~winter_fleet.hub.events.broker.EventBroker`, replays
the buffered tail newer than its ``Last-Event-ID``, then streams live until it disconnects, its
tenant's broker is dropped, what its viewer reaches in the tenant changes, or its session logs out — ids
are monotonic, so an event caught in both is emitted once.
:class:`Cursor`/:class:`Stream` are the runner-shared machinery; only the reserved open-of-stream
comment names this daemon."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.event_log import EventLogSeverity
from winter_fleet.foundation.events.stream import Cursor, CursorRefused, Stream, StreamView, WholeView
from winter_fleet.foundation.instants import as_utc, iso_utc
from winter_fleet.foundation.roles import dto
from winter_fleet.hub.api import problems
from winter_fleet.hub.api.access import Access, RequestAccess, anywhere, gate, request_access
from winter_fleet.hub.api.auth import reject_runner_principal
from winter_fleet.hub.api.auth_session import Members, PresentedSession, RequestTenant, in_tenant, tenant_bound
from winter_fleet.hub.api.locators import listed_projects
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.api.project_params import QueryProject
from winter_fleet.hub.api.resolution import shutdown_event
from winter_fleet.hub.api.usernames import Usernames, username_or_none, usernames
from winter_fleet.hub.auth.grants import IReadTenantGrants
from winter_fleet.hub.auth.memberships import IReadMembershipRepository
from winter_fleet.hub.auth.models import ResolvedIdentity
from winter_fleet.hub.auth.reach import AllProjects
from winter_fleet.hub.auth.sessions import IReadSessionRepository
from winter_fleet.hub.auth.users import IReadUserRepository
from winter_fleet.hub.config import AUTH_MODE_NONE, HubConfig
from winter_fleet.hub.domain.chunk.live_reads import OpenEscalationReads
from winter_fleet.hub.domain.chunk.model import ActivityEntry, ActivityFeed, EventFeed, EventPosition, OperationalEvent
from winter_fleet.hub.domain.chunk.ports.events import FeedLens, IReadChunkEventsRepository
from winter_fleet.hub.domain.kernel.pagination import DEFAULT_LIMIT, MAX_LIMIT, MalformedCursor
from winter_fleet.hub.domain.projects.model import IReadProjectRepository, ProjectId
from winter_fleet.hub.domain.runners.registration import IReadRunnerRegistry
from winter_fleet.hub.events.broker import EventBroker
from winter_fleet.hub.events.narrowed_view import NarrowedView
from winter_fleet.hub.events.project_lens import ProjectLens
from winter_fleet.wire.activity import ActivityResponse, ActivityView
from winter_fleet.wire.events import EventsResponse, EventView

router = APIRouter(prefix="/api", tags=["meta"], dependencies=[Depends(tenant_bound)])

_VIEW = Depends(gate(Permission.FLEET_VIEW, at=anywhere))

RESERVED_COMMENT = ": blizzard hub event stream\n\n"
# The activity read is bounded below the hub's general list maximum: 200 is a real ceiling here.
FEED_MAX_LIMIT = 200


@dataclass(frozen=True)
class StreamReads:
    """The tenant's broker a stream subscribes to, the registry its project lens reads served runners from, and what
    its viewer may do now — ``None`` once their session or membership has ended. Without ``access_now`` the access its
    gate resolved stands: nothing can change it."""

    events: EventBroker
    registry: IReadRunnerRegistry
    access_now: Callable[[], Access | None] | None = None


@inject_sync
def _streaming(
    request: Request,
    tenant: RequestTenant,
    events: FromDishka[EventBroker],
    registry: FromDishka[IReadRunnerRegistry],
    projects: FromDishka[IReadProjectRepository],
    memberships: FromDishka[IReadMembershipRepository],
    grants: FromDishka[IReadTenantGrants],
    sessions: FromDishka[IReadSessionRepository | None],
    config: FromDishka[HubConfig],
) -> StreamReads:
    identity = tenant.identity
    id_hash = PresentedSession(request).id_hash
    if config.auth.mode == AUTH_MODE_NONE or not isinstance(identity, ResolvedIdentity):
        return StreamReads(events, registry)

    def access_now() -> Access | None:
        if sessions is None or id_hash is None or sessions.get_by_hash(id_hash) is None:
            return None
        held = Members(memberships, grants).grants_of_member(tenant.scope.tenant, identity.user_id)
        return None if held is None else Access(in_tenant(identity, tenant.scope.tenant, held), projects)

    return StreamReads(events, registry, access_now)


@router.get("/events/stream", include_in_schema=False, dependencies=[Depends(reject_runner_principal)])
async def events_stream(
    request: Request,
    streaming: Annotated[StreamReads, Depends(_streaming)],
    shutdown: Annotated[asyncio.Event, Depends(shutdown_event)],
    project: QueryProject = None,
    viewer: Annotated[ResolvedIdentity | None, _VIEW] = None,
    access: Annotated[Access | None, Depends(request_access)] = None,
) -> StreamingResponse:
    """Subscribe to the live event stream of the request's tenant, resuming from ``Last-Event-ID`` if
    present. The stream ends when the tenant's broker is dropped, when a change to the viewer's grants or
    membership in the tenant commits, or when the session it was opened under logs out. ``?project=`` sends only the
    frames :class:`ProjectLens` selects for that project, the replay tail's included. ``?from=latest`` skips the
    replay ring and sends only events published after the subscription registered; an unknown ``from`` value,
    or ``from=latest`` with ``?last_event_id=``, is a ``422``. Without ``fleet:view`` across the tenant, the
    stream is a :class:`NarrowedView` of the projects it counts in."""
    cursor = _cursor(request)
    if access is not None:
        listed_projects(access, Permission.FLEET_VIEW, project)

    async def settle() -> StreamView | None:
        if streaming.access_now is None:
            return await _stream_view(streaming.registry, access, project)
        now = await run_in_threadpool(streaming.access_now)
        return None if now is None else await _stream_view(streaming.registry, now, project)

    owner = viewer.user_id if viewer is not None else None
    session = PresentedSession(request).id_hash if viewer is not None else None
    stream = Stream(
        streaming.events, request, cursor, RESERVED_COMMENT, shutdown, settle=settle, owner=owner, session=session
    )
    return StreamingResponse(stream.frames(), media_type="text/event-stream")


def _cursor(request: Request) -> Cursor:
    try:
        return Cursor.of(request)
    except CursorRefused as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc


async def _stream_lens(registry: IReadRunnerRegistry, project: ProjectId) -> ProjectLens:
    """The stream's lens for ``project``, its served-runner set read off the event loop, now and on each refresh."""

    async def serving() -> frozenset[str]:
        return await run_in_threadpool(registry.runners_serving, project)

    return ProjectLens(project, await serving(), serving)


async def _stream_view(
    registry: IReadRunnerRegistry, access: Access | None, project: ProjectId | None
) -> StreamView | None:
    """What a stream sends: every frame, or those ``?project=``'s :class:`ProjectLens` selects, when ``fleet:view``
    counts across the tenant; else a :class:`NarrowedView` of the projects it counts in, ``project`` alone when named;
    ``None`` when it counts in none of them. A stream opened with no gate resolved (no ``access``) reads the whole
    tenant."""
    where = access.where(Permission.FLEET_VIEW) if access is not None else AllProjects()
    if isinstance(where, AllProjects):
        return WholeView(None if project is None else (await _stream_lens(registry, project)).admits)
    shown = where if project is None else where & {project}
    return NarrowedView(shown) if shown else None


def _feed_lenses(registry: IReadRunnerRegistry, access: Access, project: ProjectId | None) -> list[FeedLens | None]:
    """The lenses a feed reads under, one read each: ``[None]`` for the whole tenant, when ``fleet:view`` counts across
    it and no ``?project=`` narrows it; else one per project read."""
    listed = listed_projects(access, Permission.FLEET_VIEW, project)
    if isinstance(listed, AllProjects):
        return [None]
    return [FeedLens(one, registry.runners_serving(one)) for one in sorted(listed)]


def _distinct[Row](rows: Iterable[Row], key: Callable[[Row], object]) -> list[Row]:
    """``rows`` with a row two lenses both kept read once."""
    return list({key(row): row for row in rows}.values())


def _runner_names(registry: IReadRunnerRegistry, runner_ids: Iterable[str | None]) -> dict[str, str]:
    """The registered names of the runners a feed's rows name — one batched registry read."""
    return registry.names_for(runner_id for runner_id in runner_ids if runner_id is not None)


def _event_view(row: OperationalEvent, runner_names: Mapping[str, str]) -> EventView:
    return EventView(
        id=row.id,
        recorded_at=iso_utc(row.recorded_at),
        severity=row.severity,
        kind=row.kind,
        runner_id=row.runner_id,
        runner_name=runner_names.get(row.runner_id) if row.runner_id is not None else None,
        chunk_id=row.chunk_id,
        lease_id=row.lease_id,
        node_name=row.node_name,
        message=row.message,
        detail=row.detail,
    )


@dto
@dataclass(frozen=True)
class Events:
    rows: Sequence[OperationalEvent]
    #: The rows' runners' registered names, keyed by runner id.
    runner_names: Mapping[str, str]
    #: The cursor of the next page, ``None`` on the last one.
    next_cursor: str | None = None

    def response(self) -> EventsResponse:
        return EventsResponse(
            events=[_event_view(row, self.runner_names) for row in self.rows], next_cursor=self.next_cursor
        )


@router.get(
    "/events",
    response_model=EventsResponse,
    dependencies=[Depends(reject_runner_principal), _VIEW],
)
@inject_sync
def list_events(
    events_reads: FromDishka[IReadChunkEventsRepository],
    open_escalations: FromDishka[OpenEscalationReads],
    registry: FromDishka[IReadRunnerRegistry],
    access: RequestAccess,
    severity: Annotated[EventLogSeverity | None, Query()] = None,
    runner_id: Annotated[str | None, Query()] = None,
    chunk_id: Annotated[str | None, Query()] = None,
    since: Annotated[datetime | None, Query()] = None,
    until: Annotated[datetime | None, Query()] = None,
    kind: Annotated[str | None, Query()] = None,
    cursor: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    project: QueryProject = None,
) -> EventsResponse:
    """One page of the ``event_log`` unified with open escalations, newest first.

    The ``severity`` / ``runner_id`` / ``chunk_id`` / ``since`` / ``until`` / ``kind`` / ``project`` filters apply to
    both halves, the event log and the open escalations alike: ``since`` is inclusive, ``until`` exclusive, and
    ``kind`` an exact match (``needs-human`` selects only the escalations). Under ``project``, a row naming a chunk
    is kept when the chunk is the project's, a row naming only a runner when that runner serves it, and a row naming
    neither always. A tz-naive ``since`` or ``until`` is coerced to UTC so the escalations' aware ``recorded_at``
    comparison never raises against it. ``next_cursor``, when present, is the ``cursor`` of the next, older page.
    Without ``fleet:view`` across the tenant, the feed is the union of each project's it counts in, kept as under
    ``project``."""
    try:
        before = EventPosition.decode(cursor) if cursor is not None else None
    except MalformedCursor as exc:
        raise ProblemHTTPException(partial(problems.malformed_cursor_problem, exc)) from exc
    since_utc = as_utc(since) if since is not None else None
    until_utc = as_utc(until) if until is not None else None
    lenses = _feed_lenses(registry, access, project)
    events = _distinct(
        (
            row
            for lens in lenses
            for row in events_reads.list_events(
                severity=severity,
                runner_id=runner_id,
                chunk_id=chunk_id,
                since=since_utc,
                until=until_utc,
                kind=kind,
                before=before,
                limit=EventFeed.over_read(limit),
                lens=lens,
            )
        ),
        lambda row: row.id,
    )
    # Escalations project as critical, runner-less events. Without a chunk filter, their
    # candidate scan is intentional: open-ness is derived by ChunkFacts and volume is low.
    escalations = (
        [
            e
            for lens in lenses
            for e in open_escalations.list_open_escalations(
                project=lens.project if lens is not None else None, chunk_id=chunk_id
            )
            if e.matches(
                severity=severity,
                runner_id=runner_id,
                chunk_id=chunk_id,
                since=since_utc,
                until=until_utc,
                kind=kind,
                before=before,
            )
        ]
        if (severity is None or severity is EventLogSeverity.CRITICAL) and runner_id is None
        else []
    )
    feed = EventFeed.page(events, escalations, limit=limit)
    return Events(feed.rows, _runner_names(registry, (row.runner_id for row in feed.rows)), feed.next_cursor).response()


def _activity_view(row: ActivityEntry, runner_names: Mapping[str, str], people: Usernames) -> ActivityView:
    return ActivityView(
        type=row.type,
        key=row.key,
        at=iso_utc(row.at),
        chunk_id=row.chunk_id,
        status=row.status,
        prev_status=row.prev_status,
        node=row.node,
        prev_node=row.prev_node,
        transition_from=row.transition_from,
        transition_to=row.transition_to,
        runner_id=row.runner_id,
        runner_name=runner_names.get(row.runner_id) if row.runner_id is not None else None,
        cause=row.cause,
        graph_id=row.graph_id,
        severity=row.severity,
        kind=row.kind,
        by=username_or_none(people, row.by),
        reason=row.reason,
    )


@dto
@dataclass(frozen=True)
class Activity:
    rows: Sequence[ActivityEntry]
    #: The rows' runners' registered names, keyed by runner id.
    runner_names: Mapping[str, str]
    #: Whoever the rows name as acting, by current username, keyed by user id.
    people: Usernames

    def response(self) -> ActivityResponse:
        return ActivityResponse(activity=[_activity_view(row, self.runner_names, self.people) for row in self.rows])


@router.get(
    "/activity",
    response_model=ActivityResponse,
    dependencies=[Depends(reject_runner_principal), _VIEW],
)
@inject_sync
def list_activity(
    events: FromDishka[IReadChunkEventsRepository],
    registry: FromDishka[IReadRunnerRegistry],
    clock: FromDishka[IClock],
    users: FromDishka[IReadUserRepository],
    access: RequestAccess,
    since: Annotated[datetime | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=FEED_MAX_LIMIT)] = DEFAULT_LIMIT,
    project: QueryProject = None,
) -> ActivityResponse:
    """The activity backfill — the three already-bounded per-source activity reads merged,
    sorted newest-first, and capped. ``project`` narrows each source as ``GET /api/events`` does: chunk facts
    to the project's chunks, a runner's pause facts to the runners serving it.

    ``since`` defaults to 24h before the server's current time. A tz-naive ``since`` is coerced to
    UTC so it never raises against the store's aware timestamps. Without ``fleet:view`` across the tenant, each source
    is the union of each project's it counts in."""
    since_utc = as_utc(since) if since is not None else clock.now() - timedelta(hours=24)
    lenses = _feed_lenses(registry, access, project)
    chunk_changed = _distinct(
        (
            row
            for lens in lenses
            for row in events.activity_facts_since(
                since_utc, limit=limit, project=lens.project if lens is not None else None
            )
        ),
        lambda row: row.key,
    )
    activity = _distinct(
        (row for lens in lenses for row in events.activity_events_since(since_utc, limit=limit, lens=lens)),
        lambda row: row.id,
    )
    served = None if None in lenses else {runner for lens in lenses if lens is not None for runner in lens.runners}
    runner_changed = registry.list_pause_facts_since(since_utc, limit=limit, runners=served)
    rows = ActivityFeed.of(chunk_changed, activity, runner_changed, limit=limit).rows
    return Activity(
        rows, _runner_names(registry, (row.runner_id for row in rows)), usernames(users, (row.by for row in rows))
    ).response()
