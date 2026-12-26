"""Chunk routes — the anonymous **operator** surface.

Controllers stay read-only over the store (``bzh:controller-read-only``); list/detail
reads derive status and current node from facts (``bzh:facts-not-status``), never a
stored column. The work-item read is a pass-through whose contents are never persisted.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.chunk_status import TERMINAL_STATUSES, ChunkStatus
from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.instants import as_utc, iso_utc
from winter_fleet.foundation.roles import collaborator
from winter_fleet.hub.api import chunk_events, problems, problems_chunks
from winter_fleet.hub.api.access import Access, RequestAccess, anywhere, gate, in_body
from winter_fleet.hub.api.auth import reject_runner_principal
from winter_fleet.hub.api.auth_session import tenant_bound
from winter_fleet.hub.api.board_window import BOARD_DONE_WINDOW
from winter_fleet.hub.api.chunk_detail import ChunkDetailLoader, render_chunk_detail
from winter_fleet.hub.api.chunk_edit import ChunkPatchBody
from winter_fleet.hub.api.chunk_frames import ChunkFrameLoader
from winter_fleet.hub.api.chunk_views import ChunkViewAssembler, ingest_conflict_refusal
from winter_fleet.hub.api.graph_names import GraphNames, graph_by_ref
from winter_fleet.hub.api.locators import in_projects, listed_projects, of_chunk, store_project
from winter_fleet.hub.api.narrowed import Viewed
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.api.problem_rendering import declared_problem_response
from winter_fleet.hub.api.project_label_fields import project_label_fields
from winter_fleet.hub.api.project_params import QueryProject, body_project, project_of_call, project_ref
from winter_fleet.hub.api.shown_chunks import shown_chunks
from winter_fleet.hub.api.urgencies import stated_urgency, urgency_refusal
from winter_fleet.hub.api.work_item_authors import tenant_author_names
from winter_fleet.hub.api.work_item_reads import read_chunk_work_items, viewed_chunk_work_items
from winter_fleet.hub.auth.models import ResolvedIdentity
from winter_fleet.hub.auth.reach import AllProjects, Project
from winter_fleet.hub.delivery.flow_changes import FlowAnnouncer
from winter_fleet.hub.domain.chunk.errors import ChunkNotFound
from winter_fleet.hub.domain.chunk.ingest import (
    EmptyIngest,
    IngestConflict,
    IngestItemProjectMismatch,
    IngestProjectAmbiguous,
    IngestProjectUnknown,
    IngestService,
    IngestSourceNotLinked,
    configured_sources,
    ingest_work_refs,
)
from winter_fleet.hub.domain.chunk.live_reads import LiveHolderReads
from winter_fleet.hub.domain.chunk.model import Chunk, ChunkFacts, FleetSummary, WorkRef
from winter_fleet.hub.domain.chunk.ports.delivery import IReadChunkDeliveryRepository
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.execution.decisions import NotEscalated, RequeueService
from winter_fleet.hub.domain.execution.detach import DetachService, NotRouted
from winter_fleet.hub.domain.graph.authoring import DefaultGraphRetired, DefaultGraphService
from winter_fleet.hub.domain.graph.model import IReadGraphRepository, TargetGraphRetired
from winter_fleet.hub.domain.kernel.hub_source import RESERVED_HUB_SOURCE_NAME
from winter_fleet.hub.domain.kernel.pagination import DEFAULT_LIMIT, MAX_LIMIT, MalformedCursor
from winter_fleet.hub.domain.operations.complete import CompleteService
from winter_fleet.hub.domain.operations.delete import (
    ChunkHasDependents,
    ChunkNotDeletable,
    DeleteService,
)
from winter_fleet.hub.domain.operations.demote import ChunkNotDemotable, DemoteService
from winter_fleet.hub.domain.operations.edit import (
    ChunkAlreadyMoved,
    ChunkNotEditable,
    EditService,
    ForcedNodeUnknown,
    MigrationTargetIsCurrentPin,
)
from winter_fleet.hub.domain.operations.pause import ChunkNotPausable, PauseService
from winter_fleet.hub.domain.operations.promote import ChunkNotPromotable, PromoteService
from winter_fleet.hub.domain.operations.queue import ContradictoryPlacement, NotInList, Placement, SelfAnchoredMove
from winter_fleet.hub.domain.operations.restart import (
    ChunkNotRestartable,
    RestartCurrentNodeUnknown,
    RestartGraphPinChanged,
    RestartNodeUnknown,
    RestartService,
)
from winter_fleet.hub.domain.operations.stop import ChunkNotStoppable, StopService
from winter_fleet.hub.domain.projects.links import IReadProjectLinks
from winter_fleet.hub.domain.projects.model import IReadProjectRepository, ProjectId
from winter_fleet.hub.domain.runners.registration import IReadRunnerRegistry
from winter_fleet.hub.domain.urgency.model import UrgencyRetired, UrgencyUnknown
from winter_fleet.hub.domain.urgency.services import UrgencyReading
from winter_fleet.hub.events.broker import EventBroker
from winter_fleet.hub.graphs import PackagedDefaultGraph
from winter_fleet.hub.scopes.narrowed import NarrowedReads
from winter_fleet.hub.work_sources.source import IWorkSourceRegistry
from winter_fleet.wire.chunk import (
    BoardDonePolicyView,
    ChunkCompleteRequest,
    ChunkCountsView,
    ChunkDeleteRequest,
    ChunkDeleteResponse,
    ChunkDetail,
    ChunkIngestRequest,
    ChunkIngestResponse,
    ChunkPatchRequest,
    ChunkPatchResponse,
    ChunkPauseRequest,
    ChunkPlacementRequest,
    ChunkRequeueRequest,
    ChunkRestartRequest,
    ChunksPageView,
    ChunkStopRequest,
    ChunkSummary,
    WorkItemsView,
)
from winter_fleet.wire.fleet import FleetSummaryView
from winter_fleet.wire.project import ProjectRequiredBody, SourceNotLinkedBody

#: How many of the most recently finished ``done`` chunks stay on it however old, per tenant (per project
#: under ``?project=``) — the board's Done lane is never emptier than this while that many exist.
BOARD_DONE_FLOOR = 10

router = APIRouter(
    prefix="/api", tags=["chunks"], dependencies=[Depends(reject_runner_principal), Depends(tenant_bound)]
)

Records = FromDishka[IReadChunkRecordRepository]
Frames = FromDishka[ChunkFrameLoader]
Events = FromDishka[EventBroker]
FlowChanges = FromDishka[FlowAnnouncer]
Views = FromDishka[ChunkViewAssembler]


@collaborator
@dataclass(frozen=True)
class OpenDecision:
    """The announcement of a chunk's graph gate, from post-write state the caller already holds."""

    events: EventBroker

    def publish(self, chunk_id: str, facts: ChunkFacts, chunk: Chunk | None) -> None:
        """Emit ``decision-opened`` if ``facts`` carry a live, unresolved gate."""
        decision = facts.live_gate()
        if decision is not None:
            self.events.publish_decision_opened(
                chunk_id,
                decision.decision_id,
                key=f"decisions:{decision.decision_id}",
                project_id=chunk.project_id if chunk is not None else None,
            )


def _ingest_project(
    ingest: IngestService,
    projects: IReadProjectRepository,
    access: Access,
    pointers: list[WorkRef],
    named: ProjectId | None,
) -> ProjectId:
    """The project an ingest of ``pointers`` mints into: ``named``, or the one its configured sources agree on,
    or the one its hub items record, among the projects its caller sees — so candidates of which the caller sees one
    choose that one. When nothing it holds names one the caller sees, the call acts in the only project its caller
    sees, :class:`ProjectRequired` otherwise — so a project hidden from them is never chosen."""
    try:
        chosen = ingest.choose_project(pointers, named)
    except IngestProjectUnknown:
        return project_of_call(projects, access).project_id
    except IngestProjectAmbiguous as exc:
        seen = tuple(project_id for project_id in exc.candidates if access.sees(project_id))
        if len(seen) == 1:
            return seen[0]
        if not seen:
            return project_of_call(projects, access).project_id
        raise IngestProjectAmbiguous(seen) from exc
    if not access.sees(chosen):
        return project_of_call(projects, access).project_id
    return chosen


def _claimed(
    tokens: Sequence[str],
    sources: IWorkSourceRegistry,
    links: IReadProjectLinks,
    access: Access,
    reads: NarrowedReads,
) -> list[WorkRef]:
    """The pointer each of ``tokens`` names, in order; ``422`` for the first no work source claims, listing the
    sources the caller views. A token of a source no project the caller sees links is answered as unclaimed too."""
    resolved = [sources.resolve(token) for token in tokens]
    hidden: set[str] = set()
    if not access.sees_every_project():
        configured = configured_sources([pointer for pointer in resolved if pointer is not None])
        linking = links.projects_linking_sources(configured)
        hidden = {source for source in configured if not any(map(access.sees, linking.get(source, ())))}
    pointers: list[WorkRef] = []
    for token, pointer in zip(tokens, resolved, strict=True):
        if pointer is not None and pointer.source not in hidden:
            pointers.append(pointer)
            continue
        viewed = {source.slug for source in reads.work_sources.list_all(include_retired=False)}
        named = ", ".join(sorted(viewed.union([RESERVED_HUB_SOURCE_NAME]).intersection(sources.names())))
        detail = f"token {token!r} is not claimed by any configured work source (configured: {named})"
        refusal = ProblemHTTPException(partial(problems_chunks.ingest_token_unclaimed_problem, detail))
        raise refusal if pointer is None else access.refusing(refusal)
    return pointers


def _mismatch_refusal(exc: IngestItemProjectMismatch, access: Access) -> ProblemHTTPException:
    """The refusal of a hub item recording another project, named only when the caller sees it; an item they do not see
    is recorded as hidden from them."""
    if access.sees(exc.recorded):
        return ProblemHTTPException(partial(problems_chunks.ingest_item_project_mismatch_problem, str(exc)))
    detail = f"hub item {exc.pointer.source}:{exc.pointer.ref} records another project than the ingest's"
    return access.refusing(ProblemHTTPException(partial(problems_chunks.ingest_item_project_mismatch_problem, detail)))


def ingest_project_refusal(
    request: Request,
    projects: IReadProjectRepository,
    sources: IWorkSourceRegistry,
    exc: IngestProjectAmbiguous | IngestSourceNotLinked,
    access: Access,
) -> JSONResponse:
    """An ingest's project refusal as its ``422`` body: ``source_not_linked`` naming the source and
    the project it is not linked to (``null`` when it is linked to none, or to one the caller does not see); otherwise
    ``project_required`` listing the candidates the tokens left open that the caller sees."""
    if isinstance(exc, IngestSourceNotLinked):
        seen = exc.project is not None and access.sees(exc.project)
        project = projects.get(exc.project) if exc.project is not None and seen else None
        body: BaseModel = SourceNotLinkedBody(
            message=str(exc),
            source=exc.source,
            slug=sources.source_label(exc.source),
            project=project_ref(project) if project is not None else None,
        )
    else:
        seen = tuple(project_id for project_id in exc.candidates if access.sees(project_id))
        found = projects.get_many(list(seen))
        candidates = [found[project_id] for project_id in seen if project_id in found]
        message = str(IngestProjectAmbiguous(seen))
        required = ProjectRequiredBody(message=message, projects=[project_ref(project) for project in candidates])
        declared = declared_problem_response(
            request, problems.project_choice_problem(required, instance=request.url.path)
        )
        if declared is not None:
            return declared
        body = required
    return JSONResponse(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, content={"detail": body.model_dump()})


@router.post(
    "/chunks",
    response_model=ChunkIngestResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(gate(Permission.CHUNK_INGEST, at=in_body))],
)
@inject_sync
def ingest_chunk(
    request: ChunkIngestRequest,
    http_request: Request,
    projects: FromDishka[IReadProjectRepository],
    urgencies: FromDishka[UrgencyReading],
    sources: FromDishka[IWorkSourceRegistry],
    ingest: FromDishka[IngestService],
    default_graph: FromDishka[DefaultGraphService],
    packaged: FromDishka[PackagedDefaultGraph],
    frames: Frames,
    events: Events,
    access: RequestAccess,
    links: FromDishka[IReadProjectLinks],
    reads: Viewed,
) -> object:
    """Ingest by source-native token into the project named, or the one the tokens' sources agree on. 422 on an
    unheld project, an unclaimed token, ``project_required``, ``source_not_linked``, a hub item of another project,
    or ``urgency_unknown``/``urgency_retired``; 409 on a pointer a live chunk holds; 503 when every default-named
    graph is retired (the operator's brake: re-enable one or mint a new one). Once the project is chosen, one the caller
    cannot see answers as an unknown project, and ``403`` names it when ``chunk:ingest`` does not count there."""
    # Resolution before minting, and before the live-holder check: an unresolvable
    # token should not consult the store, and the request rejects as a whole.
    named = body_project(request.project, projects, access=access).project_id if request.project is not None else None
    urgency = stated_urgency(request.urgency, urgencies)
    pointers = _claimed(request.tokens, sources, links, access, reads)
    try:
        # The batch is refused before the default graph resolves, which may mint one.
        pointers = ingest_work_refs(pointers)
        project = _ingest_project(ingest, projects, access, pointers, named)
    except EmptyIngest as exc:
        raise ProblemHTTPException(partial(problems_chunks.ingest_empty_problem, str(exc))) from exc
    except (IngestProjectAmbiguous, IngestSourceNotLinked) as exc:
        return ingest_project_refusal(http_request, projects, sources, exc, access)
    except IngestItemProjectMismatch as exc:
        raise _mismatch_refusal(exc, access) from exc
    access.require(Permission.CHUNK_INGEST, Project(project))
    try:
        graph = default_graph.ensure_default(packaged.doc, definition_yaml=packaged.yaml)
    except DefaultGraphRetired as exc:
        raise ProblemHTTPException(partial(problems_chunks.default_graph_retired_problem, str(exc))) from exc
    try:
        chunk_id = ingest.ingest(pointers, graph=graph, project=project, urgency=urgency)
    except (UrgencyUnknown, UrgencyRetired) as exc:  # retired after the edge's check
        raise urgency_refusal(exc) from exc
    except IngestSourceNotLinked as exc:  # unlinked after the project was chosen
        return ingest_project_refusal(http_request, projects, sources, exc, access)
    except IngestConflict as exc:
        raise ingest_conflict_refusal(sources, reads, exc) from exc
    except IngestItemProjectMismatch as exc:  # a hub item of a project the choice could not see
        raise _mismatch_refusal(exc, access) from exc
    chunk_events.ChunkChanged.of(frames, chunk_id, prev_status=None).publish(cause="minted", key=f"chunks:{chunk_id}")
    events.publish_queue_changed([project])  # mint adds the chunk to the backlog list
    return ChunkIngestResponse(chunk_id=chunk_id, **project_label_fields(project, projects.get(project)))


@router.get("/chunks", response_model=ChunksPageView, dependencies=[Depends(gate(Permission.FLEET_VIEW, at=anywhere))])
@inject_sync
def list_chunks(
    views: Views,
    records: Records,
    fact_reads: FromDishka[IReadChunkFactsRepository],
    graphs: FromDishka[IReadGraphRepository],
    clock: FromDishka[IClock],
    project: QueryProject,
    access: RequestAccess,
    cursor: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    board_window: Annotated[bool, Query()] = False,
) -> ChunksPageView:
    """The fleet chunk list — derived status per chunk, bounded and keyset-paginated;
    ``?project=`` narrows the rows to that project's chunks, in the same order.

    Reads only what the page renders: facts, routes, blocked markings, and live holders are
    each resolved for the page's chunks and pointers through narrowed, batched reads. A pointer
    the page renders held live by a chunk outside it, or a dependent's prerequisite outside it,
    still resolves — the narrowing happens in the store, not by dropping the off-page side.

    Rows are kept only of the projects ``fleet:view`` counts in: one such project narrows in the store, several drop
    the page's other rows, so a page can come back short. A ``?project=`` the caller does not see answers as an
    unknown one."""
    listed = listed_projects(access, Permission.FLEET_VIEW, project)
    project = store_project(listed)
    # ``board_window`` keeps the newest ``done`` chunks as a floor, so a page can come back short. A ``project``
    # holding fewer than the floor reads past it: no index orders finishing facts by project.
    done_since = clock.now() - BOARD_DONE_WINDOW if board_window else None
    done_floor = records.newest_done(limit=BOARD_DONE_FLOOR, project=project) if board_window else []
    names = GraphNames(graphs)
    try:
        page = records.list_page(
            cursor=cursor, limit=limit, done_since=done_since, done_kept=done_floor, project=project
        )
    except MalformedCursor as exc:
        raise ProblemHTTPException(partial(problems.malformed_cursor_problem, exc)) from exc
    facts = fact_reads.load_facts_for([c.chunk_id for c in page.chunks])
    if done_since is not None:
        # The store's exclusion leaves a same-instant movement tie in; the derivation settles it. A floor
        # member is exempt: it stays however old.
        floor = set(done_floor)
        page_chunks = [
            c
            for c in page.chunks
            if c.chunk_id in floor or not ChunkFacts.or_default(facts.get(c.chunk_id)).finished_before(done_since)
        ]
    else:
        page_chunks = page.chunks
    page_chunks = [c for c in page_chunks if in_projects(listed, c.project_id)]
    return ChunksPageView(
        chunks=[view.summary() for view in views.page(page_chunks, facts, names)],
        next_cursor=page.next_cursor,
        board_done_policy=(
            BoardDonePolicyView(
                window_seconds=int(BOARD_DONE_WINDOW.total_seconds()),
                floor=BOARD_DONE_FLOOR,
                done_since=iso_utc(done_since),
            )
            if done_since is not None
            else None
        ),
    )


@router.get(
    "/chunk-counts",
    response_model=ChunkCountsView,
    dependencies=[Depends(gate(Permission.FLEET_VIEW, at=anywhere))],
)
@inject_sync
def chunk_counts(
    facts: FromDishka[IReadChunkFactsRepository],
    project: QueryProject,
    access: RequestAccess,
    done_since: Annotated[datetime | None, Query()] = None,
) -> ChunkCountsView:
    """The all-time fleet count per derived status — over exactly the chunks
    ``GET /api/chunks`` pages over, with no window applied; ``?project=`` counts that
    project's chunks alone. With ``done_since``, ``done_since`` answers how many of the ``done`` ones finished at or
    after that instant; the caller chooses the boundary. Counts only the projects ``fleet:view`` counts in."""
    listed = listed_projects(access, Permission.FLEET_VIEW, project)
    filters: list[ProjectId | None] = [None] if isinstance(listed, AllProjects) else [*sorted(listed)]
    counts = dict.fromkeys(ChunkStatus, 0)
    for one in filters:
        for st, n in facts.status_counts(project=one).items():
            counts[st] += n
    since = as_utc(done_since) if done_since is not None else None
    return ChunkCountsView(
        done_since=(sum(facts.done_since_count(since, project=one) for one in filters) if since is not None else None),
        total=sum(counts.values()),
        terminal=sum(n for st, n in counts.items() if st in TERMINAL_STATUSES),
        **{st.value: n for st, n in counts.items()},
    )


@dataclass(frozen=True)
class FleetPulse:
    """Every chunk's derived status folded to the four fleet-summary counts."""

    facts: IReadChunkFactsRepository

    def view(self) -> FleetSummaryView:
        """Not a route of its own here. Derives each chunk's status the same way
        :func:`list_chunks` does, but yields only the four bucket integers, so the payload
        is a fixed four numbers regardless of fleet size. Reads only the live fleet's
        statuses (``bzh:live-set-read``) with one bulk read rather than fanning
        ``load_facts`` out per chunk — a terminal chunk counts toward no bucket."""
        summary = FleetSummary.of(self.facts.load_live_statuses().values())
        return FleetSummaryView(
            ready=summary.ready,
            running=summary.running,
            waiting=summary.waiting,
            needs=summary.needs,
        )


class LandingFactView(BaseModel):
    sequence: int
    repo: str
    commit_hash: str
    landed_at: datetime


class LandingFactsPage(BaseModel):
    items: list[LandingFactView]
    next_cursor: int | None


class CloseIntentView(BaseModel):
    sequence: int
    source: str
    ref: str
    enqueued_at: datetime
    retired_at: datetime | None


class CloseClosureView(BaseModel):
    sequence: int
    source: str
    ref: str
    outcome: str
    recorded_at: datetime


class CloseAttemptView(BaseModel):
    sequence: int
    intent_id: int
    attempted_at: datetime
    outcome: str
    resume_at: datetime | None


class CloseDiagnostic(BaseModel):
    intents: list[CloseIntentView]
    next_intent_cursor: int | None
    closures: list[CloseClosureView]
    next_closure_cursor: int | None
    attempts: list[CloseAttemptView]
    next_attempt_cursor: int | None


@router.get(
    "/chunks/{chunk_id}/close-diagnostic",
    response_model=CloseDiagnostic,
    dependencies=[Depends(gate(Permission.FLEET_VIEW, at=of_chunk))],
)
@inject_sync
def close_diagnostic(
    chunk_id: str,
    records: Records,
    delivery: FromDishka[IReadChunkDeliveryRepository],
    intent_cursor: Annotated[int, Query(ge=0)] = 0,
    closure_cursor: Annotated[int, Query(ge=0)] = 0,
    attempt_cursor: Annotated[int, Query(ge=0)] = 0,
    attempt_intent_id: Annotated[int | None, Query(ge=1)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
) -> CloseDiagnostic:
    """Page close evidence independently in durable write order; never return failure details."""
    if records.get(chunk_id) is None:
        raise ProblemHTTPException(partial(problems.chunk_not_found_problem, chunk_id))
    intents = delivery.close_intents(chunk_id, after=intent_cursor, limit=limit + 1)
    closures = delivery.close_closures(chunk_id, after=closure_cursor, limit=limit + 1)
    selected_intent = attempt_intent_id if attempt_intent_id is not None else (intents[0].sequence if intents else None)
    attempts = (
        delivery.close_attempts(chunk_id, selected_intent, after=attempt_cursor, limit=limit + 1)
        if selected_intent is not None
        else []
    )
    return CloseDiagnostic(
        intents=[CloseIntentView.model_validate(row, from_attributes=True) for row in intents[:limit]],
        next_intent_cursor=intents[limit - 1].sequence if len(intents) > limit else None,
        closures=[CloseClosureView.model_validate(row, from_attributes=True) for row in closures[:limit]],
        next_closure_cursor=closures[limit - 1].sequence if len(closures) > limit else None,
        attempts=[CloseAttemptView.model_validate(row, from_attributes=True) for row in attempts[:limit]],
        next_attempt_cursor=attempts[limit - 1].sequence if len(attempts) > limit else None,
    )


@router.get(
    "/chunks/{chunk_id}/landing-facts",
    response_model=LandingFactsPage,
    dependencies=[Depends(gate(Permission.FLEET_VIEW, at=of_chunk))],
)
@inject_sync
def landing_facts(
    chunk_id: str,
    records: Records,
    delivery: FromDishka[IReadChunkDeliveryRepository],
    cursor: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
) -> LandingFactsPage:
    """Page durable repository landings in write order."""
    if records.get(chunk_id) is None:
        raise ProblemHTTPException(partial(problems.chunk_not_found_problem, chunk_id))
    facts = delivery.landing_facts(chunk_id, after=cursor, limit=limit + 1)
    page = facts[:limit]
    return LandingFactsPage(
        items=[
            LandingFactView(sequence=f.sequence, repo=f.repo, commit_hash=f.commit_hash, landed_at=f.landed_at)
            for f in page
        ],
        next_cursor=page[-1].sequence if len(facts) > limit else None,
    )


@router.get(
    "/chunks/{chunk_id}",
    response_model=ChunkDetail,
    dependencies=[Depends(gate(Permission.FLEET_VIEW, at=of_chunk))],
)
@inject_sync
def get_chunk(chunk_id: str, loader: FromDishka[ChunkDetailLoader]) -> ChunkDetail:
    """One chunk aggregate in full — derived status, current node, route."""
    return chunk_detail(chunk_id, loader)


def chunk_detail(chunk_id: str, loader: ChunkDetailLoader) -> ChunkDetail:
    """One chunk aggregate in full, as the operator and the fleet read it; 404 for an unknown chunk."""
    inputs = loader.load(chunk_id)
    if inputs is None:
        raise ProblemHTTPException(partial(problems.chunk_not_found_problem, chunk_id))
    return render_chunk_detail(inputs)


@router.post(
    "/chunks/{chunk_id}/requeues",
    response_model=ChunkSummary,
    status_code=status.HTTP_202_ACCEPTED,
)
@inject_sync
def requeue_chunk(
    chunk_id: str,
    records: Records,
    requeues: FromDishka[RequeueService],
    frames: Frames,
    events: Events,
    views: Views,
    identity: Annotated[ResolvedIdentity, Depends(gate(Permission.CHUNK_CONTROL, at=of_chunk))],
    request: ChunkRequeueRequest | None = None,
) -> ChunkSummary:
    """Close an escalation by supersession: requeue at the current node, recording who requeued and the
    optional body's note. At a human-judged node the requeue opens a decision unless the visit still holds one."""
    chunk = records.get(chunk_id)
    if chunk is None:
        raise ProblemHTTPException(partial(problems.chunk_not_found_problem, chunk_id))
    change = chunk_events.ChunkChanged.before(frames, chunk_id)
    try:
        requeue_id = requeues.requeue(chunk, by=identity.user_id, note=request.note if request is not None else None)
    except ChunkNotFound as exc:
        raise ProblemHTTPException(partial(problems.chunk_disappeared_problem, exc)) from exc
    except NotEscalated as exc:
        raise ProblemHTTPException(partial(problems_chunks.chunk_not_escalated_problem, str(exc))) from exc
    facts = change.publish(cause="requeued", key=f"requeues:{requeue_id}")
    OpenDecision(events).publish(chunk_id, facts, chunk)
    events.publish_queue_changed([chunk.project_id])  # requeue can re-admit the chunk to the queue
    return views.view(chunk, facts=facts).summary()


@router.post(
    "/chunks/{chunk_id}/restart",
    response_model=ChunkSummary,
    status_code=status.HTTP_202_ACCEPTED,
)
@inject_sync
def restart_chunk(
    chunk_id: str,
    request: ChunkRestartRequest,
    records: Records,
    graphs: FromDishka[IReadGraphRepository],
    restarts: FromDishka[RestartService],
    frames: Frames,
    events: Events,
    flows: FlowChanges,
    views: Views,
    identity: Annotated[ResolvedIdentity, Depends(gate(Permission.CHUNK_CONTROL, at=of_chunk))],
) -> ChunkSummary:
    """Force a chunk onto a node now, on a freshly minted session.

    At a bumped epoch, so the running attempt is fenced out and the holding runner re-enters;
    ``node`` omitted means its current node, or the entry of the graph it lands on when it never
    moved. 409 refuses a terminal chunk, an unmatched name, or its own pin; 404 an unknown target."""
    chunk = records.get(chunk_id)
    if chunk is None:
        raise ProblemHTTPException(partial(problems.chunk_not_found_problem, chunk_id))
    graph = graphs.get(chunk.graph_id)
    if graph is None:
        raise ProblemHTTPException(problems.pinned_graph_missing_problem)
    to_graph = graph_by_ref(graphs, request.to_graph) if request.to_graph is not None else None
    change = chunk_events.ChunkChanged.before(frames, chunk_id)
    try:
        restarted = restarts.restart(
            chunk, graph, node_name=request.node, by=identity.user_id, to_graph=to_graph, note=request.note
        )
    except ChunkNotFound as exc:
        raise ProblemHTTPException(partial(problems.chunk_disappeared_problem, exc)) from exc
    except ChunkNotRestartable as exc:
        raise ProblemHTTPException(partial(problems_chunks.chunk_not_restartable_problem, str(exc))) from exc
    except RestartCurrentNodeUnknown as exc:
        raise ProblemHTTPException(partial(problems_chunks.current_node_not_on_graph_problem, str(exc))) from exc
    except RestartNodeUnknown as exc:
        raise ProblemHTTPException(partial(problems_chunks.node_not_on_graph_problem, str(exc))) from exc
    except RestartGraphPinChanged as exc:
        raise ProblemHTTPException(partial(problems_chunks.restart_graph_pin_changed_problem, str(exc))) from exc
    except TargetGraphRetired as exc:
        raise ProblemHTTPException(partial(problems_chunks.target_graph_retired_problem, str(exc))) from exc
    except MigrationTargetIsCurrentPin as exc:
        raise ProblemHTTPException(partial(problems_chunks.migration_target_is_current_pin_problem, str(exc))) from exc
    facts = change.publish(cause="restarted", key=f"chunk_restarts:{restarted.fact_id}")
    flows.announce(restarted.withdrawn)
    events.publish_queue_changed([chunk.project_id])  # an unrouted chunk re-enters the queue at the target node
    # Re-read: a cross-graph move re-pinned the chunk, and the row's node name resolves off that pin.
    return views.view(records.get(chunk_id) or chunk, facts=facts).summary()


@router.post(
    "/chunks/{chunk_id}/detach",
    response_model=ChunkSummary,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(gate(Permission.CHUNK_CONTROL, at=of_chunk))],
)
@inject_sync
def detach_chunk(
    chunk_id: str, records: Records, detaches: FromDishka[DetachService], frames: Frames, events: Events, views: Views
) -> ChunkSummary:
    """Forcibly release a chunk from its runner without touching any escalation."""
    chunk = records.get(chunk_id)
    if chunk is None:
        raise ProblemHTTPException(partial(problems.chunk_not_found_problem, chunk_id))
    change = chunk_events.ChunkChanged.before(frames, chunk_id)
    try:
        released_id = detaches.detach(chunk)
    except NotRouted as exc:
        raise ProblemHTTPException(partial(problems_chunks.chunk_not_routed_problem, str(exc))) from exc
    facts = change.publish(cause="detached", key=f"route_released:{released_id}")
    events.publish_queue_changed([chunk.project_id])  # a detached chunk re-enters the ready queue
    return views.view(chunk, facts=facts).summary()


@router.post(
    "/chunks/{chunk_id}/pause",
    response_model=ChunkSummary,
    status_code=status.HTTP_202_ACCEPTED,
)
@inject_sync
def pause_chunk(
    chunk_id: str,
    request: ChunkPauseRequest,
    records: Records,
    pauses: FromDishka[PauseService],
    frames: Frames,
    events: Events,
    views: Views,
    identity: Annotated[ResolvedIdentity, Depends(gate(Permission.CHUNK_CONTROL, at=of_chunk))],
) -> ChunkSummary:
    """Set a chunk's operator pause brake — the claim is kept, unlike detach."""
    return paused(chunk_id, identity.user_id, records, pauses, frames, events, views, shown_as=identity.username)


def paused(
    chunk_id: str,
    by: str,
    records: IReadChunkRecordRepository,
    pauses: PauseService,
    frames: ChunkFrameLoader,
    events: EventBroker,
    views: ChunkViewAssembler,
    *,
    shown_as: str | None = None,
) -> ChunkSummary:
    """Pause ``chunk_id`` as ``by``, as the operator and the fleet pause it; 404 unknown, 409 unpausable.
    ``shown_as`` names the acting person on the live update — their username, never ``by``'s user id."""
    chunk = records.get(chunk_id)
    if chunk is None:
        raise ProblemHTTPException(partial(problems.chunk_not_found_problem, chunk_id))
    change = chunk_events.ChunkChanged.before(frames, chunk_id)
    try:
        pause_fact_id = pauses.pause(chunk, by=by)
    except ChunkNotFound as exc:
        raise ProblemHTTPException(partial(problems.chunk_disappeared_problem, exc)) from exc
    except ChunkNotPausable as exc:
        raise ProblemHTTPException(partial(problems.chunk_not_pausable_problem, exc)) from exc
    facts = change.publish(cause="paused", key=f"chunk_pause_facts:{pause_fact_id}", by=shown_as)
    events.publish_queue_changed([chunk.project_id])  # a pause moves the chunk out of the ready queue
    return views.view(chunk, facts=facts).summary()


@router.post(
    "/chunks/{chunk_id}/resume",
    response_model=ChunkSummary,
    status_code=status.HTTP_202_ACCEPTED,
)
@inject_sync
def resume_chunk(
    chunk_id: str,
    request: ChunkPauseRequest,
    records: Records,
    pauses: FromDishka[PauseService],
    frames: Frames,
    events: Events,
    views: Views,
    identity: Annotated[ResolvedIdentity, Depends(gate(Permission.CHUNK_CONTROL, at=of_chunk))],
) -> ChunkSummary:
    """Clear a chunk's operator pause brake — idempotent, never refused."""
    return resumed(chunk_id, identity.user_id, records, pauses, frames, events, views, shown_as=identity.username)


def resumed(
    chunk_id: str,
    by: str,
    records: IReadChunkRecordRepository,
    pauses: PauseService,
    frames: ChunkFrameLoader,
    events: EventBroker,
    views: ChunkViewAssembler,
    *,
    shown_as: str | None = None,
) -> ChunkSummary:
    """Resume ``chunk_id`` as ``by``, as the operator and the fleet resume it; 404 unknown.
    ``shown_as`` names the acting person on the live update — their username, never ``by``'s user id."""
    chunk = records.get(chunk_id)
    if chunk is None:
        raise ProblemHTTPException(partial(problems.chunk_not_found_problem, chunk_id))
    change = chunk_events.ChunkChanged.before(frames, chunk_id)
    pause_fact_id = pauses.resume(chunk, by=by)
    facts = change.publish(cause="resumed", key=f"chunk_pause_facts:{pause_fact_id}", by=shown_as)
    events.publish_queue_changed([chunk.project_id])  # a resume can re-admit the chunk to the queue
    return views.view(chunk, facts=facts).summary()


@router.post(
    "/chunks/{chunk_id}/stop",
    response_model=ChunkSummary,
    status_code=status.HTTP_202_ACCEPTED,
)
@inject_sync
def stop_chunk(
    chunk_id: str,
    request: ChunkStopRequest,
    records: Records,
    stops: FromDishka[StopService],
    frames: Frames,
    events: Events,
    flows: FlowChanges,
    views: Views,
    identity: Annotated[ResolvedIdentity, Depends(gate(Permission.CHUNK_CONTROL, at=of_chunk))],
) -> ChunkSummary:
    """Terminally abandon CHUNK — the operator's last-resort verb.

    Records the ``chunk_stopped`` fact so the chunk derives ``stopped`` and never
    re-derives ``ready``, releases any live route, and supersedes any open escalation. 409
    when the chunk is already ``done`` or ``stopped`` — stopping is not retroactive."""
    chunk = records.get(chunk_id)
    if chunk is None:
        raise ProblemHTTPException(partial(problems.chunk_not_found_problem, chunk_id))
    change = chunk_events.ChunkChanged.before(frames, chunk_id)
    try:
        stopped = stops.stop(chunk, by=identity.user_id)
    except ChunkNotFound as exc:
        raise ProblemHTTPException(partial(problems.chunk_disappeared_problem, exc)) from exc
    except ChunkNotStoppable as exc:
        raise ProblemHTTPException(partial(problems_chunks.chunk_not_stoppable_problem, str(exc))) from exc
    facts = change.publish(cause="stopped", key=f"chunk_stopped:{stopped.fact_id}")
    flows.announce(stopped.withdrawn)
    events.publish_queue_changed([chunk.project_id])  # a stopped chunk is never offered for claim again
    return views.view(chunk, facts=facts).summary()


@router.post(
    "/chunks/{chunk_id}/complete",
    response_model=ChunkSummary,
    status_code=status.HTTP_202_ACCEPTED,
)
@inject_sync
def complete_chunk(
    chunk_id: str,
    request: ChunkCompleteRequest,
    records: Records,
    completions: FromDishka[CompleteService],
    frames: Frames,
    events: Events,
    flows: FlowChanges,
    views: Views,
    identity: Annotated[ResolvedIdentity, Depends(gate(Permission.CHUNK_CONTROL, at=of_chunk))],
) -> ChunkSummary:
    """Manually complete CHUNK, from any non-``done`` status, including ``stopped``.
    Records the ``chunk_completed`` fact so the chunk derives ``done``, releases any live route,
    closes its flow submissions waiting their turn, and makes the chunk's work refs eligible for closure. Idempotent:
    completing an already-``done`` chunk is a harmless no-op. 404 only when the chunk is
    unknown."""
    chunk = records.get(chunk_id)
    if chunk is None:
        raise ProblemHTTPException(partial(problems.chunk_not_found_problem, chunk_id))
    change = chunk_events.ChunkChanged.before(frames, chunk_id)
    try:
        completed = completions.complete(chunk, by=identity.user_id)
    except ChunkNotFound as exc:
        raise ProblemHTTPException(partial(problems.chunk_disappeared_problem, exc)) from exc
    key = f"chunk_completed:{completed.fact_id}" if completed is not None else None
    facts = change.publish(cause="completed", key=key)
    if completed is not None:
        flows.announce(completed.withdrawn)
    events.publish_queue_changed([chunk.project_id])  # a completed chunk is never offered for claim again
    return views.view(chunk, facts=facts).summary()


def _placement_of(request: ChunkPlacementRequest | None) -> Placement:
    """The :class:`Placement` a promote or demote body names — ``422`` when it names contradictory ones."""
    if request is None:
        return Placement()
    try:
        return Placement(after_chunk_id=request.after_chunk_id, to_top=request.to_top)
    except ContradictoryPlacement as exc:
        raise ProblemHTTPException(partial(problems_chunks.contradictory_placement_problem, str(exc))) from exc


@router.post(
    "/chunks/{chunk_id}/promote",
    response_model=ChunkSummary,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(gate(Permission.CHUNK_CONTROL, at=of_chunk))],
)
@inject_sync
def promote_chunk(
    chunk_id: str,
    records: Records,
    promotions: FromDishka[PromoteService],
    frames: Frames,
    events: Events,
    views: Views,
    request: ChunkPlacementRequest | None = None,
) -> ChunkSummary:
    """Promote a not-ready chunk to ready so a runner may claim it.

    It lands at the ready queue's tail unless the optional body names an anchor or the top.
    Idempotent: promoting a currently promoted chunk is a harmless no-op. 404 when the chunk
    is unknown; 409 when a not-currently-promoted chunk is already ``done`` or ``stopped``, or the
    anchor is not in the ready queue; 422 for a self-anchor."""
    placement = _placement_of(request)
    chunk = records.get(chunk_id)
    if chunk is None:
        raise ProblemHTTPException(partial(problems.chunk_not_found_problem, chunk_id))
    change = chunk_events.ChunkChanged.before(frames, chunk_id)
    try:
        promoted_id = promotions.promote(chunk, placement=placement)
    except ChunkNotFound as exc:
        raise ProblemHTTPException(partial(problems.chunk_disappeared_problem, exc)) from exc
    except ChunkNotPromotable as exc:
        raise ProblemHTTPException(partial(problems_chunks.chunk_not_promotable_problem, str(exc))) from exc
    except NotInList as exc:
        raise ProblemHTTPException(partial(problems_chunks.not_in_list_problem, str(exc))) from exc
    except SelfAnchoredMove as exc:
        raise ProblemHTTPException(partial(problems_chunks.self_anchored_move_problem, str(exc))) from exc
    key = f"chunk_promoted:{promoted_id}" if promoted_id is not None else None
    facts = change.publish(cause="promoted", key=key)
    events.publish_queue_changed([chunk.project_id])  # a promoted chunk enters the ready queue
    return views.view(chunk, facts=facts).summary()


@router.post(
    "/chunks/{chunk_id}/demote",
    response_model=ChunkSummary,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(gate(Permission.CHUNK_CONTROL, at=of_chunk))],
)
@inject_sync
def demote_chunk(
    chunk_id: str,
    records: Records,
    demotions: FromDishka[DemoteService],
    frames: Frames,
    events: Events,
    views: Views,
    request: ChunkPlacementRequest | None = None,
) -> ChunkSummary:
    """Demote a ready chunk back to not-ready, keeping its id, history, edges, pin, and defaults.

    It lands at the backlog's tail unless the optional body names an anchor or the top.
    Idempotent: demoting a chunk that is not currently promoted is a harmless no-op. 404 when the
    chunk is unknown; 409 naming the status when the chunk is claimed, delivering, gated on a human,
    or ended, or the anchor is not in the backlog; 422 for a self-anchor."""
    placement = _placement_of(request)
    chunk = records.get(chunk_id)
    if chunk is None:
        raise ProblemHTTPException(partial(problems.chunk_not_found_problem, chunk_id))
    change = chunk_events.ChunkChanged.before(frames, chunk_id)
    try:
        demoted_id = demotions.demote(chunk, placement=placement)
    except ChunkNotFound as exc:
        raise ProblemHTTPException(partial(problems.chunk_disappeared_problem, exc)) from exc
    except ChunkNotDemotable as exc:
        raise ProblemHTTPException(partial(problems_chunks.chunk_not_demotable_problem, str(exc))) from exc
    except NotInList as exc:
        raise ProblemHTTPException(partial(problems_chunks.not_in_list_problem, str(exc))) from exc
    except SelfAnchoredMove as exc:
        raise ProblemHTTPException(partial(problems_chunks.self_anchored_move_problem, str(exc))) from exc
    key = f"chunk_demoted:{demoted_id}" if demoted_id is not None else None
    facts = change.publish(cause="demoted", key=key)
    events.publish_queue_changed([chunk.project_id])  # a demoted chunk leaves the ready queue
    return views.view(chunk, facts=facts).summary()


@router.patch(
    "/chunks/{chunk_id}",
    response_model=ChunkPatchResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(gate(Permission.CHUNK_CONTROL, at=of_chunk))],
)
@inject_sync
def patch_chunk(
    chunk_id: str,
    request: ChunkPatchRequest,
    records: Records,
    edits: FromDishka[EditService],
    graphs: FromDishka[IReadGraphRepository],
    urgencies: FromDishka[UrgencyReading],
    projects: FromDishka[IReadProjectRepository],
    frames: Frames,
    events: Events,
    views: Views,
) -> ChunkPatchResponse:
    """Apply the body's fields in one all-or-nothing edit; an urgency change also publishes the queue's change.
    404 for an unknown chunk or an unresolvable graph, 422 for a blank value, ``urgency_unknown``/``urgency_retired``,
    or a ``null`` ``urgency``; 409 for a refused edit."""
    chunk = records.get(chunk_id)
    if chunk is None:
        raise ProblemHTTPException(partial(problems.chunk_not_found_problem, chunk_id))
    change = chunk_events.ChunkChanged.before(frames, chunk_id)
    try:
        plan = ChunkPatchBody(request, edits, graphs, urgencies).apply(chunk)
    except ChunkNotFound as exc:
        raise ProblemHTTPException(partial(problems.chunk_disappeared_problem, exc)) from exc
    except ChunkNotEditable as exc:
        raise ProblemHTTPException(partial(problems_chunks.chunk_not_editable_problem, str(exc))) from exc
    except ChunkAlreadyMoved as exc:
        raise ProblemHTTPException(partial(problems_chunks.chunk_already_moved_problem, str(exc))) from exc
    except TargetGraphRetired as exc:
        raise ProblemHTTPException(partial(problems_chunks.target_graph_retired_problem, str(exc))) from exc
    except MigrationTargetIsCurrentPin as exc:
        raise ProblemHTTPException(partial(problems_chunks.migration_target_is_current_pin_problem, str(exc))) from exc
    except ForcedNodeUnknown as exc:
        raise ProblemHTTPException(partial(problems_chunks.node_not_on_graph_problem, str(exc))) from exc

    updated = records.get(chunk_id)
    assert updated is not None, "the chunk existed a moment ago and this edit does not delete chunks"
    facts = change.publish(cause="edited")
    if plan.urgency_id is not None or "environments_wanted" in request.model_fields_set:
        events.publish_queue_changed([updated.project_id])
    view = views.view(updated, facts=facts)
    return ChunkPatchResponse(
        chunk_id=chunk_id,
        environments_wanted=updated.environments_wanted,
        graph_id=updated.graph_id,
        default_model=list(updated.default_model),
        default_effort=updated.default_effort,
        default_harnesses=list(updated.default_harnesses),
        intended_migration=view.intended_migration(),
        urgency=view.urgency(),
        **project_label_fields(
            updated.project_id, projects.get(updated.project_id) if updated.project_id is not None else None
        ),
    )


@router.delete(
    "/chunks/{chunk_id}",
    response_model=ChunkDeleteResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
@inject_sync
def delete_chunk(
    chunk_id: str,
    request: ChunkDeleteRequest,
    records: Records,
    deletes: FromDishka[DeleteService],
    frames: Frames,
    events: Events,
    identity: Annotated[ResolvedIdentity, Depends(gate(Permission.CHUNK_CONTROL, at=of_chunk))],
    reads: Viewed,
) -> ChunkDeleteResponse:
    """Delete an unacquired CHUNK, withdrawing every open ``hub:``-source item it holds
    in the same write. 404 for an unknown chunk or one a race deletes
    between resolving it and this write; 409 for one held, terminal, or a standing
    prerequisite for another chunk, naming the dependents the caller sees in that case.
    Irreversible: CHUNK is gone from every read the instant this returns."""
    chunk = records.get(chunk_id)
    if chunk is None:
        raise ProblemHTTPException(partial(problems.chunk_not_found_problem, chunk_id))
    change = chunk_events.ChunkChanged.before(frames, chunk_id)
    try:
        deleted_id = deletes.delete(chunk, by=identity.user_id)
    except ChunkNotFound as exc:
        raise ProblemHTTPException(partial(problems.chunk_disappeared_problem, exc)) from exc
    except ChunkNotDeletable as exc:
        raise ProblemHTTPException(partial(problems_chunks.chunk_not_deletable_problem, str(exc))) from exc
    except ChunkHasDependents as exc:
        detail = exc.naming(shown_chunks(reads, exc.dependent_chunk_ids))
        raise ProblemHTTPException(partial(problems_chunks.chunk_has_dependents_problem, detail)) from exc
    change.publish(cause="deleted", key=f"chunk_deleted:{deleted_id}", by=identity.username, status=change.prev_status)
    events.publish_queue_changed([chunk.project_id])  # a deleted chunk is never offered for claim again
    return ChunkDeleteResponse(chunk_id=chunk_id)


@router.get(
    "/chunks/{chunk_id}/work-items",
    response_model=WorkItemsView,
    dependencies=[Depends(gate(Permission.FLEET_VIEW, at=of_chunk))],
)
@inject_sync
def get_work_items(
    chunk_id: str,
    reads: Viewed,
    clock: FromDishka[IClock],
) -> WorkItemsView:
    """Pass-through work items read, one entry per pointer. Contents are never persisted; a configured source's item
    may be held in memory for 5 minutes. A per-pointer resolution or forge failure becomes that entry's own ``error``
    instead of failing the whole read; a chunk with no pointers reads as an empty list, not a 404."""
    entries = viewed_chunk_work_items([chunk_id], reads, clock, include_comments=True)
    if chunk_id not in entries:
        raise ProblemHTTPException(partial(problems.chunk_not_found_problem, chunk_id))
    return WorkItemsView(items=entries[chunk_id])


def chunk_work_items(
    chunk_id: str,
    records: IReadChunkRecordRepository,
    work_refs: LiveHolderReads,
    sources: IWorkSourceRegistry,
    clock: IClock,
    runners: IReadRunnerRegistry,
) -> WorkItemsView:
    """One chunk's work items with their comments, as the fleet reads them; 404 unknown."""
    entries = read_chunk_work_items(
        [chunk_id],
        records=records,
        work_refs=work_refs,
        sources=sources,
        clock=clock,
        names=partial(tenant_author_names, runners),
        include_comments=True,
    )
    if chunk_id not in entries:
        raise ProblemHTTPException(partial(problems.chunk_not_found_problem, chunk_id))
    return WorkItemsView(items=entries[chunk_id])


# `/pm-items` is a deprecated alias onto the *same handler* as `/work-items`:
# an HTTP path is reachable by out-of-tree clients we do not ship and cannot redeploy.
router.add_api_route(
    "/chunks/{chunk_id}/pm-items",
    get_work_items,
    methods=["GET"],
    response_model=WorkItemsView,
    dependencies=[Depends(gate(Permission.FLEET_VIEW, at=of_chunk))],
    deprecated=True,
    name="get_pm_items_deprecated_alias",
    summary="Deprecated alias for GET /chunks/{chunk_id}/work-items",
    description=(
        "Deprecated: use `GET /chunks/{chunk_id}/work-items`, which this "
        "path aliases onto the identical handler and returns the identical view."
    ),
)
