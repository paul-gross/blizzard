"""Queue and backlog routes — read, replace, and group.

The ``ready`` queue and ``not_ready`` list each rank independently
(``bzh:ranking-is-per-list``); controllers stay read-only and delegate writes to the
queue-shaping domain (``bzh:controller-read-only``). Reading either list takes ``Permission.FLEET_VIEW``;
reordering one takes ``Permission.QUEUE_REORDER``, and grouping chunks ``Permission.CHUNK_CONTROL``."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, Query

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.claim_pass_reason import ClaimPassReason
from winter_fleet.foundation.queue_policy import QueueMatchPolicy
from winter_fleet.foundation.repository_history import RepositoryHistory
from winter_fleet.foundation.roles import dto
from winter_fleet.hub.api import chunk_events, problems, problems_chunks
from winter_fleet.hub.api.access import Access, Located, RequestAccess, anywhere, each_of, gate
from winter_fleet.hub.api.auth import reject_runner_principal
from winter_fleet.hub.api.auth_session import tenant_bound
from winter_fleet.hub.api.chunk_audience import ChunkAudience
from winter_fleet.hub.api.chunk_frames import ChunkFrameLoader
from winter_fleet.hub.api.chunk_views import blocked_view
from winter_fleet.hub.api.locators import chunk_located, listed_project, of_chunk
from winter_fleet.hub.api.narrowed import Viewed
from winter_fleet.hub.api.narrowed_wiring import audience_of
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.api.project_label_fields import project_label_fields
from winter_fleet.hub.api.project_params import QueryProject
from winter_fleet.hub.api.urgency_refs import urgency_ref
from winter_fleet.hub.domain.chunk.dependencies import derive_blocked_prerequisites
from winter_fleet.hub.domain.chunk.errors import ChunkNotFound
from winter_fleet.hub.domain.chunk.model import PRE_CLAIM_STATUSES, Chunk, ChunkFacts
from winter_fleet.hub.domain.chunk.ports.dependencies import IReadChunkDependenciesRepository
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.queue import QueueList
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.config.repositories import IReadRepositoryRecordRepository
from winter_fleet.hub.domain.execution.eligibility import requires_shell
from winter_fleet.hub.domain.graph.model import Graph, IReadGraphRepository
from winter_fleet.hub.domain.kernel.pagination import DEFAULT_LIMIT, MAX_LIMIT, MalformedCursor
from winter_fleet.hub.domain.operations.claim_explanation import ClaimExplanation, explain_next_claim
from winter_fleet.hub.domain.operations.queue import (
    ChunkNotGroupable,
    ChunksInDifferentProjects,
    DuplicateReorderIds,
    EqualPlacementBounds,
    FoldWaitsOnUnseen,
    FoldWouldCloseCycle,
    GroupService,
    MatchedEntry,
    NotInList,
    PassedEntry,
    PassedReason,
    PlaceAfter,
    PlaceBefore,
    PlaceBetween,
    PlaceFront,
    PlaceInGap,
    PlacementBoundsReversed,
    PlacementGapNotAdjacent,
    PlacementIntent,
    QueueEntry,
    QueueOrder,
    QueuePage,
    QueueService,
    RankedOrder,
    SelfAnchoredMove,
    entries_of,
    matched_candidates,
    queue_match_policy,
    select_matched_entry,
)
from winter_fleet.hub.domain.projects.model import IReadProjectRepository, Project, ProjectId
from winter_fleet.hub.domain.projects.targets import (
    ChunkTargets,
    TargetChunk,
    Targets,
    unoffered_without_targets,
    with_records,
)
from winter_fleet.hub.domain.runners.bindings import WorkEligibility
from winter_fleet.hub.domain.runners.registration import RunnerCapability
from winter_fleet.hub.domain.urgency.model import Urgency, UrgencyId
from winter_fleet.hub.domain.urgency.services import UrgencyReading
from winter_fleet.hub.events.broker import EventBroker
from winter_fleet.wire.chunk import WorkRefModel
from winter_fleet.wire.queue import (
    AfterPlacement,
    BacklogPageView,
    BacklogPeekEntry,
    BacklogPeekResponse,
    BacklogPositionRequest,
    BacklogReplaceRequest,
    BeforePlacement,
    BetweenPlacement,
    ChunkGroupRequest,
    ChunkGroupResponse,
    FrontPlacement,
    GapPlacement,
    NextClaimEntry,
    NextClaimPassedEntry,
    NextClaimResponse,
    NextClaimScenario,
    PlacementForm,
    PlacementRequest,
    QueuePageView,
    QueuePeekEntry,
    QueuePeekRequest,
    QueuePeekResponse,
    QueuePositionRequest,
    QueueReplaceRequest,
    RepositoryTarget,
)
from winter_fleet.wire.runner import RunnerCapability as WireRunnerCapability
from winter_fleet.wire.vocabulary import open_value

_VIEW = Depends(gate(Permission.FLEET_VIEW, at=anywhere))
_REORDER = Depends(gate(Permission.QUEUE_REORDER, at=each_of(of_chunk)))

router = APIRouter(
    prefix="/api", tags=["queue"], dependencies=[Depends(reject_runner_principal), Depends(tenant_bound)]
)


def _resolved(list_: QueueList, chunk_ids: Sequence[str], records: IReadChunkRecordRepository) -> list[Chunk]:
    """The chunks ``chunk_ids`` name, in the order named — one batched read. An id naming no chunk
    is refused as outside ``list_`` (:class:`NotInList`), the same ``409`` as one that exists
    elsewhere; a chunk that does not exist stands in no list. A repeated id resolves to the same
    chunk each time, so the domain still sees the repeat."""
    found = records.get_many(chunk_ids)
    for chunk_id in chunk_ids:
        if chunk_id not in found:
            raise NotInList(chunk_id, list_, None)
    return [found[chunk_id] for chunk_id in chunk_ids]


def _anchor_ids(form: PlacementForm) -> list[str]:
    """The chunk ids ``form`` names as anchors, in the order it names them."""
    match form:
        case FrontPlacement():
            return []
        case AfterPlacement(anchor_chunk_id=anchor) | BeforePlacement(anchor_chunk_id=anchor):
            return [anchor]
        case BetweenPlacement(after_chunk_id=after, before_chunk_id=before):
            return [after, before]
        case GapPlacement(after_chunk_id=after, before_chunk_id=before):
            return [chunk_id for chunk_id in (after, before) if chunk_id is not None]


def _resolved_placement(
    list_: QueueList, chunk_id: str, form: PlacementForm, records: IReadChunkRecordRepository
) -> tuple[Chunk, PlacementIntent]:
    """The chunk a placement moves and the intent its form names, every id resolved in one read as :func:`_resolved`
    does."""
    chunk, *anchors = _resolved(list_, [chunk_id, *_anchor_ids(form)], records)
    by_id = {anchor.chunk_id: anchor for anchor in anchors}
    match form:
        case FrontPlacement():
            return chunk, PlaceFront()
        case AfterPlacement(anchor_chunk_id=anchor):
            return chunk, PlaceAfter(by_id[anchor])
        case BeforePlacement(anchor_chunk_id=anchor):
            return chunk, PlaceBefore(by_id[anchor])
        case BetweenPlacement(after_chunk_id=after, before_chunk_id=before):
            return chunk, PlaceBetween(by_id[after], by_id[before])
        case GapPlacement(after_chunk_id=after, before_chunk_id=before):
            return chunk, PlaceInGap(
                by_id[after] if after is not None else None, by_id[before] if before is not None else None
            )


def _position_ids(request: QueuePositionRequest | BacklogPositionRequest) -> list[str]:
    """The chunk ids a ``/position`` body names: the chunk it moves, then its anchor."""
    return [request.chunk_id, *_anchor_ids(_legacy_form(request.after_chunk_id))]


def _require_reorder(
    access: Access, list_: QueueList, records: IReadChunkRecordRepository, chunk_ids: Sequence[str]
) -> None:
    """``queue:reorder`` where every chunk a reorder names lives, in one read: one the caller cannot see answers as a
    chunk ``list_`` does not hold (:func:`_resolved`'s ``409``), before anything moves."""
    found = records.get_many(chunk_ids)
    access.require_each(
        Permission.QUEUE_REORDER,
        [
            Located(
                chunk.project_id, partial(problems_chunks.not_in_list_problem, str(NotInList(chunk_id, list_, None)))
            )
            if (chunk := found.get(chunk_id)) is not None and chunk.project_id is not None
            else None
            for chunk_id in chunk_ids
        ],
    )


_POSITION_SELF_ANCHOR = "after_chunk_id must not equal chunk_id"
"""The self-anchor refusal a ``/position`` body reads, naming the one anchor field it has."""


def _legacy_form(after_chunk_id: str | None) -> PlacementForm:
    """The form a ``/position`` body names: right after ``after_chunk_id``, the top when it is ``None``."""
    if after_chunk_id is None:
        return FrontPlacement(kind="front")
    return AfterPlacement(kind="after", anchor_chunk_id=after_chunk_id)


def _replace(
    access: Access,
    list_: QueueList,
    chunk_ids: list[str],
    queue: QueueService,
    records: IReadChunkRecordRepository,
    events: EventBroker,
) -> RankedOrder:
    """Replace ``list_``'s order — the body ``PUT /api/queue`` and ``PUT /api/backlog`` share,
    differing only in which list they rank (``bzh:ranking-is-per-list``) — and return the order
    the domain wrote with the statuses it decided on."""
    try:
        ranked = queue.reorder(
            list_, _resolved(list_, chunk_ids, records), projects=access.project_limit(Permission.QUEUE_REORDER)
        )
    except DuplicateReorderIds as exc:
        raise ProblemHTTPException(partial(problems_chunks.duplicate_reorder_ids_problem, str(exc))) from exc
    except NotInList as exc:
        raise ProblemHTTPException(partial(problems_chunks.not_in_list_problem, str(exc))) from exc
    events.publish_queue_changed(chunk.project_id for chunk in ranked.moved)
    return ranked


def _place(
    access: Access,
    list_: QueueList,
    chunk_id: str,
    form: PlacementForm,
    queue: QueueService,
    records: IReadChunkRecordRepository,
    events: EventBroker,
    self_anchor_detail: str | None = None,
) -> RankedOrder:
    """Place one chunk within ``list_`` by ``form`` — the body every ``/position`` and ``/placement`` route shares,
    differing only in which list it ranks (``bzh:ranking-is-per-list``) — and return the order the move leaves with
    the statuses it decided on. The domain decides every refusal; this maps each to its problem."""
    try:
        chunk, intent = _resolved_placement(list_, chunk_id, form, records)
        ranked = queue.place(list_, chunk, intent, projects=access.project_limit(Permission.QUEUE_REORDER))
    except SelfAnchoredMove as exc:
        detail = str(exc) if self_anchor_detail is None else self_anchor_detail
        raise ProblemHTTPException(partial(problems_chunks.self_anchored_move_problem, detail)) from exc
    except EqualPlacementBounds as exc:
        raise ProblemHTTPException(partial(problems_chunks.equal_placement_bounds_problem, str(exc))) from exc
    except NotInList as exc:
        raise ProblemHTTPException(partial(problems_chunks.not_in_list_problem, str(exc))) from exc
    except PlacementBoundsReversed as exc:
        raise ProblemHTTPException(partial(problems_chunks.placement_bounds_reversed_problem, str(exc))) from exc
    except PlacementGapNotAdjacent as exc:
        raise ProblemHTTPException(partial(problems_chunks.placement_gap_not_adjacent_problem, str(exc))) from exc
    events.publish_queue_changed(chunk.project_id for chunk in ranked.moved)
    return ranked


@dto
@dataclass(frozen=True)
class Waits:
    """What a list's rows wait on: each one's unmet prerequisites its reader sees, by chunk id, and the rows waiting on
    one they do not."""

    markings: Mapping[str, list[str]]
    elsewhere: frozenset[str] = frozenset()


def _entry_view[Entry: (QueuePeekEntry, BacklogPeekEntry)](
    model: type[Entry],
    entry: QueueEntry,
    waits: Waits,
    projects: Mapping[ProjectId, Project],
    urgencies: Mapping[UrgencyId, Urgency],
) -> Entry:
    """One queue or backlog row, labelled with its chunk's project and urgency."""
    chunk = entry.chunk
    project = projects.get(chunk.project_id) if chunk.project_id is not None else None
    return model(
        chunk_id=chunk.chunk_id,
        graph_id=chunk.graph_id,
        position=entry.position,
        environments_wanted=chunk.environments_wanted,
        work_refs=[WorkRefModel(source=p.source, ref=p.ref) for p in chunk.work_refs],
        blocked=blocked_view(waits.markings.get(chunk.chunk_id)),
        blocked_elsewhere=chunk.chunk_id in waits.elsewhere,
        **project_label_fields(chunk.project_id, project),
        urgency=urgency_ref(chunk.urgency_id, urgencies),
    )


@dto
@dataclass(frozen=True)
class ReadyQueue:
    """The ready queue as a peek or a queue write renders it, in the order given. Position is the index in the order
    its reader sees, kept when a project filters the entries. ``waits`` and ``projects`` are
    resolved by :class:`QueueViewAssembler`, alongside ``entries``, so :attr:`view` stays a pure
    projection over already-fetched state rather than an I/O-performing property."""

    entries: list[QueueEntry]
    waits: Waits
    projects: dict[ProjectId, Project]
    urgencies: dict[UrgencyId, Urgency]

    @property
    def view(self) -> QueuePeekResponse:
        return QueuePeekResponse(
            entries=[
                _entry_view(QueuePeekEntry, entry, self.waits, self.projects, self.urgencies) for entry in self.entries
            ]
        )


def _domain_capabilities(capabilities: Sequence[WireRunnerCapability]) -> tuple[RunnerCapability, ...]:
    """The matched peek's wire runner capabilities, converted field for field to the domain's."""
    return tuple(
        RunnerCapability(
            harness_id=c.harness_id,
            version=c.version,
            tiers=tuple(c.tiers),
            supported_models=tuple(c.supported_models),
            default=c.default,
            available=c.available,
        )
        for c in capabilities
    )


def _demand_exclusions(chunks: Sequence[Chunk], eligibility: WorkEligibility | None) -> frozenset[str]:
    """Chunks the runner's workspace limits never offer to a matched walk."""
    if eligibility is None:
        return frozenset()
    return frozenset(
        chunk.chunk_id
        for chunk in chunks
        if chunk.project_id is not None and not eligibility.admits_demand(chunk.project_id, chunk.environments_wanted)
    )


@dto
@dataclass(frozen=True)
class WalkReads:
    """The reads a matched walk judges ``candidates`` by — their blocked markings, movement facts, and graphs — each one
    plural bulk read (``bzh:bulk-reconstitution``), so the statement count stays flat as the ready order grows."""

    markings: dict[str, list[str]]
    facts: dict[str, ChunkFacts]
    graphs: dict[str, Graph]


@dto
@dataclass(frozen=True)
class MatchedPeek:
    """The matched fleet peek — at most one ready entry of a project the calling runner
    serves that it can both work (``EligibilityCheck``) and claim (existing
    blocked-dependency marking), resolved via the same plural bulk reads
    ``bzh:bulk-reconstitution`` names, so the statement count stays flat as the ready
    order grows. ``served`` is the runner's stored served set, never the request's."""

    entry: MatchedEntry | None
    project: Project | None
    urgencies: dict[UrgencyId, Urgency]
    targets: list[RepositoryTarget]

    @property
    def view(self) -> QueuePeekResponse:  # ast-grep-ignore: bzh:property-delegates
        if self.entry is None:
            return QueuePeekResponse(entries=[])
        chunk = self.entry.chunk
        return QueuePeekResponse(
            entries=[
                QueuePeekEntry(
                    chunk_id=chunk.chunk_id,
                    graph_id=chunk.graph_id,
                    position=self.entry.position,
                    shell_node=self.entry.shell_node,
                    environments_wanted=chunk.environments_wanted,
                    work_refs=[WorkRefModel(source=p.source, ref=p.ref) for p in chunk.work_refs],
                    # A matched entry is, by construction, never blocked (`select_matched_entry`'s own
                    # policy check covers that dimension too before one is ever selected).
                    blocked=None,
                    **project_label_fields(chunk.project_id, self.project),
                    urgency=urgency_ref(chunk.urgency_id, self.urgencies),
                    repository_targets=self.targets,
                )
            ]
        )


_PASS_REASONS = {PassedReason.BLOCKED: ClaimPassReason.BLOCKED, PassedReason.INELIGIBLE: ClaimPassReason.INELIGIBLE}


def _next_claim_entry(
    chunk: Chunk, position: int, projects: Mapping[ProjectId, Project], urgencies: Mapping[UrgencyId, Urgency]
) -> NextClaimEntry:
    """One chunk a runner's walk reaches, at its claim-order position, labelled with its project and urgency."""
    project = projects.get(chunk.project_id) if chunk.project_id is not None else None
    return NextClaimEntry(
        chunk_id=chunk.chunk_id,
        graph_id=chunk.graph_id,
        position=position,
        **project_label_fields(chunk.project_id, project),
        urgency=urgency_ref(chunk.urgency_id, urgencies),
    )


def _next_claim_passed(
    entry: PassedEntry, projects: Mapping[ProjectId, Project], urgencies: Mapping[UrgencyId, Urgency]
) -> NextClaimPassedEntry:
    """One passed chunk with why, its reason mapped onto the wire's own vocabulary."""
    return NextClaimPassedEntry(
        **_next_claim_entry(entry.chunk, entry.position, projects, urgencies).model_dump(),
        reason=_PASS_REASONS[entry.reason],
        prerequisite=entry.prerequisite,
        prerequisite_count=entry.prerequisite_count,
    )


@dto
@dataclass(frozen=True)
class NextClaim:
    """One runner's next claim, explained (:func:`explain_next_claim`) over every served ready chunk, a superset of a
    hold peek's candidates, so one read feeds every walk. ``explanation`` assumes the runner prepares at the repository
    targets a peek names; ``without_targets`` is the same walk for a runner that prepares at none, skipping the chunks
    it is never offered. No claim bar is applied."""

    explanation: ClaimExplanation
    without_targets: ClaimExplanation
    projects: dict[ProjectId, Project]
    urgencies: dict[UrgencyId, Urgency]

    @property
    def view(self) -> NextClaimResponse:
        projects, urgencies = self.projects, self.urgencies
        own = _next_claim_scenario(self.explanation, projects, urgencies)
        return NextClaimResponse(
            next=own.next,
            passed=own.passed,
            passed_total=own.passed_total,
            unserved=own.unserved,
            if_holding=own.if_holding,
            held_at=own.held_at,
            without_repository_targets=_next_claim_scenario(self.without_targets, projects, urgencies),
        )


def _next_claim_scenario(
    explained: ClaimExplanation, projects: Mapping[ProjectId, Project], urgencies: Mapping[UrgencyId, Urgency]
) -> NextClaimScenario:
    """One explanation as the wire's scenario — the fields the response carries for its own, plus ``excluded``."""
    return NextClaimScenario(
        next=None
        if explained.next is None
        else _next_claim_entry(explained.next.chunk, explained.next.position, projects, urgencies),
        passed=[_next_claim_passed(entry, projects, urgencies) for entry in explained.passed],
        passed_total=explained.passed_total,
        unserved=explained.unserved,
        if_holding=None
        if explained.if_holding is None
        else _next_claim_entry(explained.if_holding.chunk, explained.if_holding.position, projects, urgencies),
        held_at=[_next_claim_passed(entry, projects, urgencies) for entry in explained.held_at],
        excluded=explained.excluded,
    )


class QueueViewAssembler:
    """Builds every queue and backlog view, owning the ports they render from — the chunks' facts and standing edges,
    the per-list order, the projects, urgencies and graphs rows are labelled and judged by, and the repository targets
    an offered chunk names. Callers hand it the live statuses they already read; no caller reaches a port. A list
    counts and pages only the chunks ``audience`` sees."""

    def __init__(
        self,
        facts: IReadChunkFactsRepository,
        dependencies: IReadChunkDependenciesRepository,
        order: QueueOrder,
        projects: IReadProjectRepository,
        urgencies: UrgencyReading,
        graphs: IReadGraphRepository,
        targets: ChunkTargets,
        repositories: IReadRepositoryRecordRepository,
        audience: ChunkAudience,
    ) -> None:
        self._facts = facts
        self._dependencies = dependencies
        self._order = order
        self._projects = projects
        self._urgencies = urgencies
        self._graphs = graphs
        self._targets = targets
        self._repositories = repositories
        self._audience = audience

    def legacy_peek(self, statuses: Mapping[str, ChunkStatus], *, project: ProjectId | None) -> QueuePeekResponse:
        """GET carries no capability opt-in. Preserve the visible entries' original ranks."""
        ready = self.ready(statuses, project=project).view
        graphs = self._graphs.get_many(sorted({entry.graph_id for entry in ready.entries}))
        return QueuePeekResponse(
            entries=[
                entry
                for entry in ready.entries
                if entry.graph_id in graphs and not requires_shell(graphs[entry.graph_id])
            ]
        )

    def ready(self, statuses: Mapping[str, ChunkStatus], *, project: ProjectId | None = None) -> ReadyQueue:
        """The ready queue in claim order (urgency before rank)."""
        return self.ready_ranked(self._order.claim_ordered_ready(statuses=statuses), statuses, project=project)

    def ready_ranked(
        self,
        ordered: Sequence[Chunk],
        statuses: Mapping[str, ChunkStatus],
        *,
        project: ProjectId | None = None,
    ) -> ReadyQueue:
        """The queue as ``ordered`` ranks it — a write's own decided order — decorated with
        ``statuses``' blocked markings."""
        entries = entries_of(self._seen(ordered), None if project is None else {project})
        return ReadyQueue(
            entries,
            self._waits(statuses, [entry.chunk.chunk_id for entry in entries]),
            self._projects_of(entries),
            self._urgencies.by_id(),
        )

    def backlog_ranked(self, ordered: Sequence[Chunk], statuses: Mapping[str, ChunkStatus]) -> Backlog:
        """The backlog as ``ordered`` ranks it — a write's own decided order — decorated with
        ``statuses``' blocked markings."""
        entries = entries_of(self._seen(ordered))
        return Backlog(
            entries,
            self._waits(statuses, [entry.chunk.chunk_id for entry in entries]),
            self._projects_of(entries),
            self._urgencies.by_id(),
        )

    def ready_page(
        self, statuses: Mapping[str, ChunkStatus], *, cursor: str | None, limit: int, project: ProjectId | None
    ) -> QueuePageView:
        """One keyset page of the ready queue; :class:`MalformedCursor` on an unreadable ``cursor``."""
        page = self._page(QueueList.READY, statuses, cursor=cursor, limit=limit, project=project)
        waits = self._waits(statuses, [entry.chunk.chunk_id for entry in page.entries])
        projects, urgencies = self._projects_of(page.entries), self._urgencies.by_id()
        return QueuePageView(
            entries=[_entry_view(QueuePeekEntry, entry, waits, projects, urgencies) for entry in page.entries],
            next_cursor=page.next_cursor,
        )

    def backlog_page(
        self, statuses: Mapping[str, ChunkStatus], *, cursor: str | None, limit: int, project: ProjectId | None
    ) -> BacklogPageView:
        """One keyset page of the backlog; :class:`MalformedCursor` on an unreadable ``cursor``."""
        page = self._page(QueueList.NOT_READY, statuses, cursor=cursor, limit=limit, project=project)
        waits = self._waits(statuses, [entry.chunk.chunk_id for entry in page.entries])
        projects, urgencies = self._projects_of(page.entries), self._urgencies.by_id()
        return BacklogPageView(
            entries=[_entry_view(BacklogPeekEntry, entry, waits, projects, urgencies) for entry in page.entries],
            next_cursor=page.next_cursor,
        )

    def matched_peek(
        self,
        statuses: Mapping[str, ChunkStatus],
        request: QueuePeekRequest,
        *,
        served: Collection[str],
        eligibility: WorkEligibility | None = None,
    ) -> MatchedPeek:
        ordered = self._order.claim_ordered_ready(statuses=statuses)
        policy = queue_match_policy(request.policy)
        excluded: frozenset[str] = (
            frozenset()
            if request.repository_targets
            else unoffered_without_targets(self._served_targets(ordered, served))
        )
        excluded |= _demand_exclusions(ordered, eligibility)
        per_project = request.projects is not None
        walk = self._walk_reads(
            statuses,
            matched_candidates(ordered, served=served, excluded=excluded, policy=policy, hold_per_project=per_project),
        )
        entry = select_matched_entry(
            ordered,
            served=served,
            graphs=walk.graphs,
            facts=walk.facts,
            capabilities=_domain_capabilities(request.capabilities),
            shell_checks=request.shell_checks and eligibility is not None and eligibility.registration.shell_checks,
            shell_only=request.shell_only,
            blocked=walk.markings,
            policy=policy,
            hold_per_project=per_project,
            excluded=excluded,
        )
        if entry is None:
            return MatchedPeek(None, None, {}, [])
        chunk = entry.chunk
        return MatchedPeek(
            entry,
            self._projects.get(chunk.project_id) if chunk.project_id is not None else None,
            self._urgencies.by_id(),
            self._repository_targets(chunk),
        )

    def next_claim(
        self,
        statuses: Mapping[str, ChunkStatus],
        *,
        served: Collection[str],
        capabilities: Sequence[RunnerCapability],
        eligibility: WorkEligibility | None = None,
    ) -> NextClaim:
        """One runner's next claim; ``served`` and ``capabilities`` are what the hub holds of the runner."""
        chunks = self._order.claim_ordered_ready(statuses=statuses)
        excluded = _demand_exclusions(chunks, eligibility)
        walk = self._walk_reads(
            statuses,
            matched_candidates(
                chunks,
                served=served,
                excluded=excluded,
                policy=QueueMatchPolicy.PASS_OVER,
                hold_per_project=False,
            ),
        )
        explain = partial(
            explain_next_claim,
            chunks,
            served=served,
            graphs=walk.graphs,
            facts=walk.facts,
            capabilities=capabilities,
            shell_checks=eligibility is not None and eligibility.registration.shell_checks,
            blocked=walk.markings,
        )
        explanation = explain(excluded=excluded)
        without_targets = explain(excluded=excluded | unoffered_without_targets(self._served_targets(chunks, served)))
        shown = [
            entry.chunk
            for explained in (explanation, without_targets)
            for entry in (explained.next, explained.if_holding, *explained.passed, *explained.held_at)
            if entry is not None
        ]
        project_ids = sorted({chunk.project_id for chunk in shown if chunk.project_id is not None})
        return NextClaim(explanation, without_targets, self._projects.get_many(project_ids), self._urgencies.by_id())

    def _seen(self, ordered: Sequence[Chunk]) -> list[Chunk]:
        return [chunk for chunk in ordered if self._audience.sees(chunk)]

    def _page(
        self,
        list_: QueueList,
        statuses: Mapping[str, ChunkStatus],
        *,
        cursor: str | None,
        limit: int,
        project: ProjectId | None,
    ) -> QueuePage:
        """One page of ``list_``. A reader kept to some projects pages by chunk id: a rank tells how many chunks they do
        not see were placed ahead."""
        by_chunk = self._audience.confined is not None
        return self._order.page(
            list_, statuses=statuses, cursor=cursor, limit=limit, project=project, cursor_is_chunk=by_chunk
        )

    def _waits(self, statuses: Mapping[str, ChunkStatus], dependent_ids: Sequence[str]) -> Waits:
        markings = self._blocked_markings(statuses, dependent_ids)
        confined = self._audience.confined
        if confined is None:
            return Waits(markings)
        shown = self._dependencies.standing_edges_for_dependents(dependent_ids)
        return Waits(markings, confined.hidden.waiting({each: statuses[each] for each in dependent_ids}, shown))

    def _blocked_markings(
        self, statuses: Mapping[str, ChunkStatus], dependent_ids: Sequence[str]
    ) -> dict[str, list[str]]:
        """Mark only the displayed dependents.
        The live status map still resolves on-page and off-page prerequisites; a finished
        prerequisite absent from it is resolved by id (``bzh:bulk-reconstitution``)."""
        pre_claim = [chunk_id for chunk_id in dependent_ids if statuses[chunk_id] in PRE_CLAIM_STATUSES]
        edges = self._dependencies.standing_edges_for_dependents(pre_claim)
        absent = sorted({e.prerequisite_chunk_id for e in edges} - statuses.keys())
        resolved = {chunk_id: facts.status() for chunk_id, facts in self._facts.status_facts_for(absent).items()}
        return derive_blocked_prerequisites(edges, {**statuses, **resolved})

    def _projects_of(self, entries: Iterable[QueueEntry]) -> dict[ProjectId, Project]:
        """The projects ``entries``' chunks belong to — one batched read, narrowed to the entries."""
        return self._projects.get_many(sorted({e.chunk.project_id for e in entries if e.chunk.project_id is not None}))

    def _walk_reads(self, statuses: Mapping[str, ChunkStatus], candidates: Sequence[Chunk]) -> WalkReads:
        chunk_ids = [chunk.chunk_id for chunk in candidates]
        return WalkReads(
            self._blocked_markings(statuses, chunk_ids),
            self._facts.movement_facts_for(chunk_ids),
            self._graphs.get_many(sorted({chunk.graph_id for chunk in candidates})),
        )

    def _served_targets(self, chunks: Sequence[Chunk], served: Collection[str]) -> Mapping[str, Targets]:
        """Each served chunk's effective targets, read once over every one of them (``bzh:bulk-reconstitution``) and
        never captured."""
        return self._targets.effective_for(
            [TargetChunk(chunk.chunk_id, chunk.project_id) for chunk in chunks if chunk.project_id in served]
        )

    def _repository_targets(self, chunk: Chunk) -> list[RepositoryTarget]:
        """The offered chunk's effective targets, each with the ``owner/repo`` a runner matches a worktree's origin
        against (:func:`with_records`)."""
        targets = self._targets.effective(TargetChunk(chunk.chunk_id, chunk.project_id))
        records = self._repositories.get_many(sorted(targets)) if targets else {}
        return [
            RepositoryTarget(
                repository_id=target.repository_id,
                repository_slug=record.slug,
                owner=record.fields.owner,
                repo=record.fields.repo,
                base_branch=target.base_branch,
                inherited=target.inherited,
                history=open_value(RepositoryHistory, target.history),
            )
            for target, record in with_records(targets, records)
        ]


def viewed_queues(reads: Viewed) -> QueueViewAssembler:
    """The queue and the backlog as the request's viewer reads them."""
    ports = reads.chunk_views
    return QueueViewAssembler(
        facts=ports.facts,
        dependencies=ports.dependencies,
        order=ports.order,
        projects=ports.projects,
        urgencies=ports.urgencies,
        graphs=ports.graphs,
        targets=ports.targets,
        repositories=ports.repositories,
        audience=audience_of(reads),
    )


ViewedQueues = Annotated[QueueViewAssembler, Depends(viewed_queues)]


@router.get("/queue", response_model=QueuePageView, dependencies=[_VIEW])
@inject_sync
def get_queue(
    queues: ViewedQueues,
    reads: Viewed,
    project: QueryProject,
    access: RequestAccess,
    cursor: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
) -> QueuePageView:
    """The hub-ordered ready queue, read-only and keyset-paginated
    — honours reorder/replace + grouping. It holds, numbers and pages only the chunks of the projects
    ``fleet:view`` counts in. ``?project=`` narrows it to that project's chunks, each at its position in the queue
    without the filter."""
    named = listed_project(access, Permission.FLEET_VIEW, project)
    statuses = reads.chunk_views.facts.load_live_statuses()
    try:
        return queues.ready_page(statuses, cursor=cursor, limit=limit, project=named)
    except MalformedCursor as exc:
        raise ProblemHTTPException(partial(problems.malformed_cursor_problem, exc)) from exc


@router.put(
    "/queue",
    response_model=QueuePeekResponse,
    dependencies=[_REORDER],
)
@inject_sync
def replace_queue(
    request: QueueReplaceRequest,
    queues: ViewedQueues,
    order: FromDishka[QueueService],
    records: FromDishka[IReadChunkRecordRepository],
    events: FromDishka[EventBroker],
    access: RequestAccess,
) -> QueuePeekResponse:
    """Idempotent whole-order replacement of the ready queue.

    Resolves every named id against the current ready set: ``409`` names the first id
    that is not ready, ``422`` a duplicate id. An unnamed ready chunk keeps its relative
    order, appended after the named ones."""
    _require_reorder(access, QueueList.READY, records, request.chunk_ids)
    ranked = _replace(access, QueueList.READY, request.chunk_ids, order, records, events)
    # A position write changes no chunk's status, so the statuses the unit decided on still
    # decorate the order it wrote — no second derivation.
    return queues.ready_ranked(ranked.ordered, ranked.statuses).view


@router.post(
    "/queue/position",
    response_model=QueuePeekResponse,
    dependencies=[_REORDER],
)
@inject_sync
def reposition_queue(
    request: QueuePositionRequest,
    queues: ViewedQueues,
    order: FromDishka[QueueService],
    records: FromDishka[IReadChunkRecordRepository],
    events: FromDishka[EventBroker],
    access: RequestAccess,
) -> QueuePeekResponse:
    """Single-chunk fractional reorder.

    Resolves both ids against the current ready set: ``409`` names either one if it is
    not ready, ``422`` rejects a self-anchor. ``after_chunk_id=null`` moves the chunk to
    the top of the queue."""
    _require_reorder(access, QueueList.READY, records, _position_ids(request))
    ranked = _place(
        access,
        QueueList.READY,
        request.chunk_id,
        _legacy_form(request.after_chunk_id),
        order,
        records,
        events,
        _POSITION_SELF_ANCHOR,
    )
    # A position write changes no chunk's status, so the statuses the unit decided on still
    # decorate the order it wrote — no second derivation.
    return queues.ready_ranked(ranked.ordered, ranked.statuses).view


@router.post(
    "/queue/placement",
    response_model=QueuePeekResponse,
    dependencies=[_REORDER],
)
@inject_sync
def place_in_queue(
    request: PlacementRequest,
    queues: ViewedQueues,
    order: FromDishka[QueueService],
    records: FromDishka[IReadChunkRecordRepository],
    events: FromDishka[EventBroker],
    access: RequestAccess,
) -> QueuePeekResponse:
    """Single-chunk placement in the ready queue: at the front, after or before an anchor, between two bounds, or in
    the gap between two neighbours.

    Every named chunk must be ready (``409``). A self-anchor or one chunk named as both bounds is ``422``; bounds that
    do not rank in the order named, or a gap whose edges are no longer neighbours, are ``409`` and nothing moves."""
    _require_reorder(access, QueueList.READY, records, [request.chunk_id, *_anchor_ids(request.placement)])
    ranked = _place(access, QueueList.READY, request.chunk_id, request.placement, order, records, events)
    # A position write changes no chunk's status, so the statuses the unit decided on still
    # decorate the order it wrote — no second derivation.
    return queues.ready_ranked(ranked.ordered, ranked.statuses).view


@dto
@dataclass(frozen=True)
class Backlog:
    """The hub-ordered ``not_ready`` list as every peek renders it — position is the
    order itself. ``waits`` and ``projects`` are resolved by :class:`QueueViewAssembler`, alongside
    ``entries``, so :attr:`view` stays a pure projection over already-fetched state rather
    than an I/O-performing property."""

    entries: list[QueueEntry]
    waits: Waits
    projects: dict[ProjectId, Project]
    urgencies: dict[UrgencyId, Urgency]

    @property
    def view(self) -> BacklogPeekResponse:
        return BacklogPeekResponse(
            entries=[
                _entry_view(BacklogPeekEntry, entry, self.waits, self.projects, self.urgencies)
                for entry in self.entries
            ]
        )


@router.get("/backlog", response_model=BacklogPageView, dependencies=[_VIEW])
@inject_sync
def get_backlog(
    queues: ViewedQueues,
    reads: Viewed,
    project: QueryProject,
    access: RequestAccess,
    cursor: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
) -> BacklogPageView:
    """The hub-ordered ``not_ready`` list, read-only and keyset-paginated
    — anyone who can see the fleet reads it in its order. It holds, numbers and pages only the chunks of the projects
    ``fleet:view`` counts in. ``?project=`` narrows it to that project's chunks, each at its position in the list
    without the filter."""
    named = listed_project(access, Permission.FLEET_VIEW, project)
    statuses = reads.chunk_views.facts.load_live_statuses()
    try:
        return queues.backlog_page(statuses, cursor=cursor, limit=limit, project=named)
    except MalformedCursor as exc:
        raise ProblemHTTPException(partial(problems.malformed_cursor_problem, exc)) from exc


@router.put(
    "/backlog",
    response_model=BacklogPeekResponse,
    dependencies=[_REORDER],
)
@inject_sync
def replace_backlog(
    request: BacklogReplaceRequest,
    queues: ViewedQueues,
    order: FromDishka[QueueService],
    records: FromDishka[IReadChunkRecordRepository],
    events: FromDishka[EventBroker],
    access: RequestAccess,
) -> BacklogPeekResponse:
    """Idempotent whole-order replacement of the backlog.

    Resolves every named id against the current ``not_ready`` set: ``409`` names the
    first id that is not ``not_ready``, ``422`` a duplicate id. An unnamed chunk keeps
    its relative order, appended after the named ones."""
    _require_reorder(access, QueueList.NOT_READY, records, request.chunk_ids)
    ranked = _replace(access, QueueList.NOT_READY, request.chunk_ids, order, records, events)
    # A position write changes no chunk's status, so the statuses the unit decided on still
    # decorate the order it wrote — no second derivation.
    return queues.backlog_ranked(ranked.ordered, ranked.statuses).view


@router.post(
    "/backlog/position",
    response_model=BacklogPeekResponse,
    dependencies=[_REORDER],
)
@inject_sync
def reposition_backlog(
    request: BacklogPositionRequest,
    queues: ViewedQueues,
    order: FromDishka[QueueService],
    records: FromDishka[IReadChunkRecordRepository],
    events: FromDishka[EventBroker],
    access: RequestAccess,
) -> BacklogPeekResponse:
    """Single-chunk fractional reorder within the backlog.

    Resolves both ids against the current ``not_ready`` set: ``409`` names either one if
    it is not ``not_ready``, ``422`` rejects a self-anchor. ``after_chunk_id=null`` moves
    the chunk to the top of the backlog."""
    _require_reorder(access, QueueList.NOT_READY, records, _position_ids(request))
    ranked = _place(
        access,
        QueueList.NOT_READY,
        request.chunk_id,
        _legacy_form(request.after_chunk_id),
        order,
        records,
        events,
        _POSITION_SELF_ANCHOR,
    )
    # A position write changes no chunk's status, so the statuses the unit decided on still
    # decorate the order it wrote — no second derivation.
    return queues.backlog_ranked(ranked.ordered, ranked.statuses).view


@router.post(
    "/backlog/placement",
    response_model=BacklogPeekResponse,
    dependencies=[_REORDER],
)
@inject_sync
def place_in_backlog(
    request: PlacementRequest,
    queues: ViewedQueues,
    order: FromDishka[QueueService],
    records: FromDishka[IReadChunkRecordRepository],
    events: FromDishka[EventBroker],
    access: RequestAccess,
) -> BacklogPeekResponse:
    """Single-chunk placement in the backlog, by the same forms and refusals as the ready queue's, every named chunk
    ``not_ready``."""
    _require_reorder(access, QueueList.NOT_READY, records, [request.chunk_id, *_anchor_ids(request.placement)])
    ranked = _place(access, QueueList.NOT_READY, request.chunk_id, request.placement, order, records, events)
    # A position write changes no chunk's status, so the statuses the unit decided on still
    # decorate the order it wrote — no second derivation.
    return queues.backlog_ranked(ranked.ordered, ranked.statuses).view


@router.post(
    "/chunks/{chunk_id}/group",
    response_model=ChunkGroupResponse,
    dependencies=[Depends(gate(Permission.CHUNK_CONTROL, at=of_chunk))],
)
@inject_sync
def group_chunks(
    chunk_id: str,
    request: ChunkGroupRequest,
    groups: FromDishka[GroupService],
    records: FromDishka[IReadChunkRecordRepository],
    dependencies: FromDishka[IReadChunkDependenciesRepository],
    frames: FromDishka[ChunkFrameLoader],
    events: FromDishka[EventBroker],
    access: RequestAccess,
) -> object:
    """Merge unacquired chunks into ``chunk_id``. Accepts ``not_ready`` and ``ready``
    participants alike; 409 names the first chunk a runner holds, or one
    already finished, or one of another project than the survivor's. The survivor also
    absorbs each folded chunk's standing dependency edges; 409 refuses a fold that would
    close a cycle. Every folded chunk takes ``chunk:control`` where it lives; one the caller cannot see answers as an
    unknown chunk, and so does a folded chunk waiting on a chunk of a project the caller does not reach, since the
    survivor would wait on it; ``403`` names ``fleet:view`` where they reach that project without it."""
    access.require_each(
        Permission.CHUNK_CONTROL, [chunk_located(records, merged) for merged in request.merge_chunk_ids]
    )
    for edge in dependencies.standing_edges_for_dependents(request.merge_chunk_ids):
        prerequisite = chunk_located(records, edge.prerequisite_chunk_id)
        if prerequisite is not None:
            folded = partial(problems.chunk_not_found_problem, edge.dependent_chunk_id)
            access.require_seen(Permission.FLEET_VIEW, prerequisite.project_id, folded)
    before = chunk_events.ChunkChanged.before(frames, chunk_id)
    try:
        result = groups.group(
            chunk_id, request.merge_chunk_ids, sees=lambda project_id: access.sees(ProjectId(project_id))
        )
    except FoldWaitsOnUnseen as exc:
        raise access.refusing(
            ProblemHTTPException(partial(problems.chunk_not_found_problem, exc.folded_chunk_id)), Permission.FLEET_VIEW
        ) from exc
    except ChunkNotFound as exc:
        raise ProblemHTTPException(partial(problems.chunk_disappeared_problem, exc)) from exc
    except ChunkNotGroupable as exc:
        raise ProblemHTTPException(partial(problems_chunks.chunk_not_groupable_problem, str(exc))) from exc
    except ChunksInDifferentProjects as exc:
        raise ProblemHTTPException(partial(problems_chunks.chunks_in_different_projects_problem, str(exc))) from exc
    except FoldWouldCloseCycle as exc:
        raise ProblemHTTPException(partial(problems_chunks.fold_would_close_cycle_problem, str(exc))) from exc
    # The survivor's status comes from the group result, never a ``"ready"`` constant:
    # grouping backlog chunks leaves a backlog survivor.
    survivor = result.survivor
    events.publish_queue_changed([survivor.project_id])
    key = f"chunk_grouped:{result.grouped_id}" if result.grouped_id is not None else None
    chunk_events.ChunkChanged.of(frames, survivor.chunk_id, prev_status=before.prev_status).publish(
        cause="grouped", status=result.status.value, key=key
    )
    return ChunkGroupResponse(
        chunk_id=survivor.chunk_id,
        work_refs=[WorkRefModel(source=p.source, ref=p.ref) for p in survivor.work_refs],
        merged_chunk_ids=[m for m in request.merge_chunk_ids if m != survivor.chunk_id],
    )
