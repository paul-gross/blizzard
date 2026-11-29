"""Rendering one chunk as the rows and aggregates the board reads."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from functools import partial
from typing import Final, TypedDict

from blizzard.foundation.chunk_status import TERMINAL_STATUSES, ChunkDeleteRefusal
from blizzard.foundation.ids import Id
from blizzard.foundation.instants import iso_utc
from blizzard.foundation.usage_kind import UsageKind
from blizzard.foundation.wait_kinds import WaitKind
from blizzard.hub.api import problems
from blizzard.hub.api.decisions import to_decision_view
from blizzard.hub.api.flow_places import FlowLineReads, chunk_flow_places, fact_view
from blizzard.hub.api.graph_names import GraphNames
from blizzard.hub.api.problem_exceptions import ProblemHTTPException
from blizzard.hub.api.project_label_fields import ProjectLabelFields, project_label_fields
from blizzard.hub.api.questions import question_view
from blizzard.hub.api.urgency_refs import urgency_ref
from blizzard.hub.domain.artifact.model import GitCommitArtifact, StoredArtifact
from blizzard.hub.domain.chunk.delivery_read import DeliveryRead, DeliverySources
from blizzard.hub.domain.chunk.dependencies import BlockedMarking, derive_blocked_prerequisites
from blizzard.hub.domain.chunk.ingest import IngestConflict
from blizzard.hub.domain.chunk.live_reads import LiveHolderReads
from blizzard.hub.domain.chunk.model import (
    Chunk,
    ChunkFacts,
    ChunkVerb,
    GateDecision,
    GateResolution,
    NodeQuestion,
    PauseFact,
    UsageTotal,
    WorkRef,
    holds_claim,
    verb_legal_from,
)
from blizzard.hub.domain.chunk.ports.artifacts import IReadChunkArtifactsRepository
from blizzard.hub.domain.chunk.ports.commit_links import IReadLandedCommitLinks
from blizzard.hub.domain.chunk.ports.decisions import IReadChunkDecisionsRepository
from blizzard.hub.domain.chunk.ports.dependencies import IReadChunkDependenciesRepository
from blizzard.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from blizzard.hub.domain.chunk.ports.questions import IReadChunkQuestionsRepository
from blizzard.hub.domain.chunk.ports.route import IReadChunkRouteRepository
from blizzard.hub.domain.config.repositories import CommitOrigin, RepositoryId, resolve_origin_record
from blizzard.hub.domain.delivery.declarations import declaring_chunks, delivery_declarations_for
from blizzard.hub.domain.delivery.flows import (
    FlowFact,
    PollPolicy,
    SubmissionRecord,
    bounce_is_rework,
    bounce_withdrew,
)
from blizzard.hub.domain.delivery.ports.flows import IReadFlows, IReadFlowViews
from blizzard.hub.domain.graph.model import RESERVED_TERMINAL, Graph, IReadGraphRepository
from blizzard.hub.domain.graph.progress import NodeVisit, node_progress
from blizzard.hub.domain.operations.complete import is_completion_replay
from blizzard.hub.domain.operations.edit import is_graph_editable
from blizzard.hub.domain.operations.promote import is_promotable
from blizzard.hub.domain.projects.model import IReadProjectRepository, Project, ProjectId
from blizzard.hub.domain.projects.repo_config import ProjectRepoConfig, ProjectRepoConfigs, chunk_repository_targets
from blizzard.hub.domain.projects.targets import BranchTarget, ChunkTargets, TargetChunk, Targets
from blizzard.hub.domain.runners.registration import IReadRunnerRegistry
from blizzard.hub.domain.runners.route import Route
from blizzard.hub.domain.urgency.model import Urgency, UrgencyId
from blizzard.hub.domain.urgency.services import UrgencyReading
from blizzard.hub.forge.web import web_links
from blizzard.hub.work_sources.source import IWorkSourceBindings, IWorkSourceRegistry
from blizzard.wire.chunk import (
    ArtifactView,
    BlockedView,
    BounceView,
    ChunkDetail,
    ChunkEscalationView,
    ChunkNeighborhoodView,
    ChunkRepositoryTargetView,
    ChunkSummary,
    ChunkUsageTotalView,
    ChunkUsageView,
    GraphProgressNodeView,
    IntendedMigrationView,
    LandedRepoView,
    MigrationView,
    PauseView,
    PendingView,
    PrView,
    RequeueView,
    ResolutionView,
    RestartView,
    RouteView,
    TransitionView,
    WorkRefView,
)
from blizzard.wire.flow import ChunkFlowPlaceView
from blizzard.wire.urgency import UrgencyRef
from blizzard.wire.vocabulary import open_value


class _RouteNotInjected(Enum):
    """The type of :data:`_ROUTE_NOT_INJECTED` — a single-member enum, not a plain class, so
    ``is``/``is not`` narrows the ``Route | None | _RouteNotInjected`` union for pyright."""

    TOKEN = 0


#: :class:`ChunkView`'s default route, distinct from an *injected* ``None``.
_ROUTE_NOT_INJECTED: Final = _RouteNotInjected.TOKEN


def pause_view(pause: PauseFact | None) -> PauseView | None:
    """The one place a :class:`PauseFact` becomes a :class:`PauseView` — every wire shape
    carrying pause state calls through here, so they stay in agreement by construction."""
    return PauseView(by=pause.set_by, set_at=iso_utc(pause.set_at)) if pause is not None else None


def usage_total_view(usage: UsageTotal) -> ChunkUsageTotalView:
    """The one place a :class:`UsageTotal` becomes a :class:`ChunkUsageTotalView` — every
    wire shape carrying totals calls through here, so they stay in agreement by construction."""
    return ChunkUsageTotalView(
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cache_read_tokens=usage.cache_read_tokens,
        cache_create_tokens=usage.cache_create_tokens,
        cost_usd=usage.cost_usd,
        cost_partial=usage.cost_partial,
        estimated_cost_usd=usage.estimated_cost_usd,
        billed_partial=usage.billed_partial,
    )


class _LiveHoldersNotInjected(Enum):
    """The type of :data:`_LIVE_HOLDERS_NOT_INJECTED` — the ``_RouteNotInjected`` pattern,
    reused so a ``dict[WorkRef, str] | None`` union stays narrowable for pyright."""

    TOKEN = 0


#: :class:`ChunkView`'s default: no live-holder map was given, so it resolves lazily.
_LIVE_HOLDERS_NOT_INJECTED: Final = _LiveHoldersNotInjected.TOKEN


def blocked_view(unmet_prerequisite_chunk_ids: Sequence[str] | None) -> BlockedView | None:
    """A derived marking's wire wrapping — the one home every caller of
    :func:`~blizzard.hub.domain.chunk.dependencies.derive_blocked_prerequisites` reaches through,
    queue rows and chunk views alike. Takes the dependent's whole unmet set, in
    declared order, and maps :meth:`BlockedMarking.of`'s marking onto the wire."""
    marking = BlockedMarking.of(unmet_prerequisite_chunk_ids)
    if marking is None:
        return None
    return BlockedView(prerequisite_chunk_id=marking.prerequisite_chunk_id, unmet_count=marking.unmet_count)


def ingest_conflict_refusal(sources: IWorkSourceRegistry, exc: IngestConflict) -> ProblemHTTPException:
    """The ``409`` an ingest answers when a live chunk already holds one of its pointers: the pointer by its source's
    key, with the source's current slug and the pointer's label beside it."""
    pointer = exc.pointer
    return ProblemHTTPException(
        partial(
            problems.pointer_already_held_problem,
            exc.existing_chunk_id,
            pointer.source,
            pointer.ref,
            sources.source_label(pointer.source),
            sources.label(pointer),
        )
    )


class DeliveryWireFields(TypedDict):
    open_prs: list[PrView]
    closed_prs: list[PrView]
    awaiting_external_merge: bool
    landed_repos: list[LandedRepoView]
    landed: bool


class ChunkViewAssembler:
    """Builds each :class:`ChunkView`, owning every port a chunk read renders from — the chunk's reads and edges,
    graphs, urgencies, project and delivery records, runner names, work sources, and the flow reads its places and
    bounces come from. A view reads lazily through these methods; no caller reaches a port."""

    def __init__(
        self,
        facts: IReadChunkFactsRepository,
        route: IReadChunkRouteRepository,
        holders: LiveHolderReads,
        artifacts: IReadChunkArtifactsRepository,
        decisions: IReadChunkDecisionsRepository,
        questions: IReadChunkQuestionsRepository,
        dependencies: IReadChunkDependenciesRepository,
        graphs: IReadGraphRepository,
        urgency_reading: UrgencyReading,
        projects: IReadProjectRepository,
        repo_configs: ProjectRepoConfigs,
        chunk_targets: ChunkTargets,
        commit_links: IReadLandedCommitLinks,
        registry: IReadRunnerRegistry,
        work_sources: IWorkSourceRegistry,
        flows: IReadFlows,
        flow_views: IReadFlowViews,
        lines: FlowLineReads,
    ) -> None:
        self._facts = facts
        self._route = route
        self._holders = holders
        self._artifacts = artifacts
        self._decisions = decisions
        self._questions = questions
        self._dependencies = dependencies
        self._graphs = graphs
        self._urgency_reading = urgency_reading
        self._projects = projects
        self._repo_configs = repo_configs
        self._chunk_targets = chunk_targets
        self._commit_links = commit_links
        self._registry = registry
        self._work_sources = work_sources
        self._flows = flows
        self._flow_views = flow_views
        self._lines = lines

    def view(
        self,
        chunk: Chunk,
        *,
        names: GraphNames | None = None,
        blocked: BlockedView | None = None,
        facts: ChunkFacts | None = None,
        neighborhood: ChunkNeighborhoodView | None = None,
        delete_refusal: ChunkDeleteRefusal | None = None,
    ) -> ChunkView:
        """One chunk's view. ``facts`` hands in the chunk's own facts a caller already loaded; omitted, this
        loads them."""
        return ChunkView(
            assembler=self,
            chunk=chunk,
            facts=facts if facts is not None else (self._facts.load_facts(chunk.chunk_id) or ChunkFacts(minted=True)),
            names=names or GraphNames(self._graphs),
            blocked=blocked,
            neighborhood=neighborhood,
            delete_refusal=delete_refusal,
        )

    def page(self, chunks: Sequence[Chunk], facts: Mapping[str, ChunkFacts], names: GraphNames) -> list[ChunkView]:
        """The bulk counterpart to :meth:`view`: one page's views, every read each would make resolved once through
        narrowed, batched reads. ``facts`` holds the page's already-loaded facts and ``names`` is primed here."""
        page_ids = [c.chunk_id for c in chunks]
        routes = self._route.routes_for(page_ids)
        # The dependency edges join the facts here, not inside a store (``bzh:dependency-inversion``);
        # an off-page prerequisite's status is read by id.
        edges = self._dependencies.standing_edges_for_dependents(page_ids)
        statuses = {chunk_id: chunk_facts.status() for chunk_id, chunk_facts in facts.items()}
        off_page = sorted({e.prerequisite_chunk_id for e in edges if e.prerequisite_chunk_id not in statuses})
        if off_page:
            statuses.update(
                (chunk_id, chunk_facts.status())
                for chunk_id, chunk_facts in self._facts.status_facts_for(off_page).items()
            )
        markings = derive_blocked_prerequisites(edges, statuses)
        # One priming call resolves the page's own pinned graphs' name/entry-node/node-names
        # up front — narrowed to the page, since nothing outside it is rendered.
        names.prime(chunk.graph_id for chunk in chunks)
        # The graph progress each live row carries reads its pinned graph whole, and names its visits in the graphs
        # they happened in: one reifying read and one more priming call, both narrowed to the page's live chunks.
        live = [c for c in chunks if ChunkFacts.or_default(facts.get(c.chunk_id)).status() not in TERMINAL_STATUSES]
        names.prime_graphs(chunk.graph_id for chunk in live)
        names.prime(
            graph_id
            for chunk in live
            for chunk_facts in [ChunkFacts.or_default(facts.get(chunk.chunk_id))]
            for graph_id in [
                *(t.graph_id for t in chunk_facts.transitions),
                *(m.from_graph_id for m in chunk_facts.migrations),
                *(m.to_graph_id for m in chunk_facts.migrations),
            ]
        )
        # Delivery belongs only to rendered rows: one narrowed, batched read over this page's ids.
        delivery_sources = self._artifacts.delivery_sources_for([chunk.chunk_id for chunk in chunks])
        # One read each of the page's links, records and forges serves its declarations and commit links.
        repo_config = self._repo_configs.resolve((chunk.project_id for chunk in chunks), with_forges=True)
        declarations = delivery_declarations_for(
            chunks,
            delivery_sources,
            config=repo_config,
            captured=self._declaring_captured(chunks, delivery_sources),
        )
        commit_links = self._commit_links.for_chunks(chunks, repo_config)
        # A pointer the page renders can be held live by a chunk outside it; the store narrows to live candidates.
        live_holders = self._holders.live_holders(p for chunk in chunks for p in chunk.work_refs)
        # The page's routed runners' registered names — one batched read, narrowed to the page.
        runner_names = self._registry.names_for(
            route.runner_id for chunk in chunks if (route := routes.get(chunk.chunk_id)) is not None
        )
        # The tenant's urgencies — one read of the set, joined to every row.
        urgencies = self._urgency_reading.by_id()
        # The page's projects — one batched read, narrowed to the page.
        projects = self._projects.get_many(sorted({c.project_id for c in chunks if c.project_id is not None}))
        # The page's sources, their config revisions read once on each request and never cached across requests.
        sources = self._work_sources.bindings(pointer.source for chunk in chunks for pointer in chunk.work_refs)
        # A page chunk's flow place depends on the submissions ahead of it, whose chunks need not be on the page: the
        # read covers the whole line of every flow the page's chunks hold — bounded by the line, not the fleet.
        flow_places = self.flow_places(page_ids)
        # A bounce's withdrawal reads its visit's submission: one batched read over the page's bounced chunks.
        submissions = self._flows.submissions_of_chunks(
            [chunk.chunk_id for chunk in chunks if (f := facts.get(chunk.chunk_id)) is not None and f.bounces]
        )
        return [
            ChunkView(
                assembler=self,
                chunk=chunk,
                facts=facts.get(chunk.chunk_id) or ChunkFacts(minted=True),
                route=routes.get(chunk.chunk_id),
                names=names,
                live_holders=live_holders,
                blocked=blocked_view(markings.get(chunk.chunk_id)),
                delivery=DeliveryRead.of(
                    facts.get(chunk.chunk_id) or ChunkFacts(minted=True),
                    delivery_sources.get(chunk.chunk_id, DeliverySources()),
                    declarations.get(chunk.chunk_id, []),
                    commit_links[chunk.chunk_id],
                ),
                runner_names=runner_names,
                projects=projects,
                sources=sources,
                flow_places=flow_places,
                submissions=submissions,
                urgencies=urgencies,
            )
            for chunk in chunks
        ]

    def flow_places(self, chunk_ids: Sequence[str]) -> dict[str, list[ChunkFlowPlaceView]]:
        return chunk_flow_places(self._lines, chunk_ids)

    def urgencies(self) -> Mapping[UrgencyId, Urgency]:
        return self._urgency_reading.by_id()

    def project(self, project_id: ProjectId) -> Project | None:
        return self._projects.get(project_id)

    def _declaring_captured(
        self, chunks: Sequence[Chunk], sources: Mapping[str, DeliverySources]
    ) -> dict[str, dict[RepositoryId, BranchTarget]]:
        """The captured targets of the chunks that declare delivery; no read when none does."""
        declaring = declaring_chunks(chunks, sources)
        return self._chunk_targets.captured_for([chunk.chunk_id for chunk in declaring]) if declaring else {}

    def delivery(self, chunk: Chunk, facts: ChunkFacts) -> DeliveryRead:
        """One chunk's delivery read, from its own declarations and commit links."""
        sources = self._artifacts.delivery_sources_for([chunk.chunk_id])
        repo_config = self._repo_configs.resolve([chunk.project_id], with_forges=True)
        declarations = delivery_declarations_for(
            [chunk], sources, config=repo_config, captured=self._declaring_captured([chunk], sources)
        )
        commit_links = self._commit_links.for_chunks([chunk], repo_config)
        return DeliveryRead.of(
            facts,
            sources.get(chunk.chunk_id, DeliverySources()),
            declarations.get(chunk.chunk_id, []),
            commit_links[chunk.chunk_id],
        )

    def route_of(self, chunk_id: str) -> Route | None:
        return self._route.route_of(chunk_id)

    def runner_names(self, runner_ids: Iterable[str]) -> Mapping[str, str]:
        return self._registry.names_for(runner_ids)

    def live_holders(self, work_refs: Sequence[WorkRef]) -> dict[WorkRef, str]:
        return self._holders.live_holders(work_refs)

    def source_bindings(self, source_keys: Iterable[str]) -> IWorkSourceBindings:
        return self._work_sources.bindings(source_keys)

    def artifacts(self, chunk_id: str) -> list[StoredArtifact]:
        return self._artifacts.load_artifacts(chunk_id)

    def decision(self, chunk_id: str) -> GateDecision | None:
        return self._decisions.decision_for_chunk(chunk_id)

    def resolutions(self, chunk_id: str) -> list[GateResolution]:
        return self._decisions.resolutions_for_chunk(chunk_id)

    def questions(self, chunk_id: str) -> list[NodeQuestion]:
        return self._questions.load_questions(chunk_id)

    def submissions(self, chunk_id: str) -> list[SubmissionRecord]:
        return self._flows.submissions_of(chunk_id)

    def flow_record(self, chunk_id: str) -> Sequence[FlowFact]:
        return self._flow_views.chunk_records([chunk_id]).get(chunk_id, [])

    def graph(self, graph_id: str) -> Graph | None:
        return self._graphs.get(graph_id)

    def repository_targets(self, chunk: Chunk) -> list[ChunkRepositoryTargetView]:
        """The chunk's effective targets (:func:`repository_target_views`)."""
        captured = self._chunk_targets.captured_for([chunk.chunk_id]).get(chunk.chunk_id, {})
        config = self._repo_configs.resolve([chunk.project_id], repositories=captured)
        return repository_target_views(chunk, captured, config)

    def branch_links(
        self, chunk: Chunk, rows: list[StoredArtifact]
    ) -> Callable[[StoredArtifact, GitCommitArtifact], str | None]:
        """Each git-commit artifact's branch link (:func:`branch_links`); no read when the view carries no commit."""
        if not any(isinstance(row.artifact, GitCommitArtifact) for row in rows):
            return _no_branch_link
        return branch_links(chunk, self._repo_configs.resolve([chunk.project_id], with_forges=True))


def _no_branch_link(_row: StoredArtifact, _commit: GitCommitArtifact) -> str | None:
    return None


def repository_target_views(
    chunk: Chunk, captured: Targets, config: ProjectRepoConfig
) -> list[ChunkRepositoryTargetView]:
    """The chunk's effective targets (:func:`chunk_repository_targets`): each ``captured`` one, else its live preview.
    ``config`` holds the chunk's project and its captured repositories."""
    return [
        ChunkRepositoryTargetView(
            repository_id=target.repository_id,
            repository_slug=record.slug,
            base_branch=target.base_branch,
            inherited=target.inherited,
            captured_at=iso_utc(target.captured_at) if target.captured_at is not None else None,
        )
        for target, record in chunk_repository_targets(TargetChunk(chunk.chunk_id, chunk.project_id), captured, config)
    ]


def branch_links(chunk: Chunk, config: ProjectRepoConfig) -> Callable[[StoredArtifact, GitCommitArtifact], str | None]:
    """Each git-commit artifact's branch link: the forge ``tree`` address on the record its repository resolves to by
    delivery's rules, among those the chunk's project links, standing at its mint time. ``None`` when it resolves to
    no one record (unknown, ambiguous, or not linked). ``config`` holds the chunk's project, read with forges."""
    linked = config.linked(chunk.project_id)
    records = config.linked_records() if linked else []
    forges = config.forges
    minted_at = chunk.minted_at

    def link(row: StoredArtifact, commit: GitCommitArtifact) -> str | None:
        origin = CommitOrigin.of(commit.forge or None, commit.repo or row.name)
        record = resolve_origin_record(origin, records, forges.values(), minted_at=minted_at, linked=linked)
        if record is None:
            return None
        links = web_links(forges[record.fields.forge_id])
        return links.branch_url(record.fields, commit.branch_name) if links is not None else None

    return link


@dataclass(frozen=True)
class ChunkView:
    """One chunk read — the row, the facts every derived value comes from (``bzh:facts-not-status``), and the graph
    resolver the read shares. Built by :class:`ChunkViewAssembler`, whose methods make every read it does not carry."""

    assembler: ChunkViewAssembler
    chunk: Chunk
    facts: ChunkFacts
    names: GraphNames
    route: Route | None | _RouteNotInjected = _ROUTE_NOT_INJECTED
    #: Every pointer's live holder — the caller's own already-resolved map.
    live_holders: dict[WorkRef, str] | _LiveHoldersNotInjected = _LIVE_HOLDERS_NOT_INJECTED
    #: The chunk's derived blocked marking; ``None`` when the view's builder derived none.
    blocked: BlockedView | None = None
    #: The chunk's standing-edge neighborhood — the caller's own
    #: already-derived value, the same shape ``blocked`` takes.
    neighborhood: ChunkNeighborhoodView | None = None
    #: Why a delete of the chunk would be refused — the caller's own value, derived by
    #: :func:`~blizzard.hub.domain.operations.delete.delete_refusal` from the same standing edges
    #: ``neighborhood`` is; only the detail read renders it.
    delete_refusal: ChunkDeleteRefusal | None = None
    delivery: DeliveryRead | None = None
    #: Runner names by id — the caller's own batched read; ``None`` makes each render read the names it shows.
    runner_names: Mapping[str, str] | None = None
    #: Projects by id — the caller's own batched read; ``None`` makes each render read the chunk's own project.
    projects: Mapping[ProjectId, Project] | None = None
    #: Request-scoped source resolution; absent on the single-chunk lazy path.
    sources: IWorkSourceBindings | None = None
    #: Flow places by chunk id — the caller's own read; ``None`` makes each render read the chunk's own.
    flow_places: Mapping[str, list[ChunkFlowPlaceView]] | None = None
    #: Submissions by chunk id — the caller's own batched read; ``None`` makes a bounced chunk's render read its own.
    submissions: Mapping[str, list[SubmissionRecord]] | None = None
    #: The tenant's urgencies by id, retired included, read once per response; ``None`` makes each render read them.
    urgencies: Mapping[UrgencyId, Urgency] | None = None

    def _flow_places(self) -> list[ChunkFlowPlaceView]:
        """The chunk's flow places: from the injected page read, else one read of the chunk's own line."""
        places = self.flow_places if self.flow_places is not None else self.assembler.flow_places([self.chunk.chunk_id])
        return places.get(self.chunk.chunk_id, [])

    def urgency(self) -> UrgencyRef | None:
        """The chunk's urgency reference: joined to the injected set, else to one read of the set."""
        urgencies = self.urgencies if self.urgencies is not None else self.assembler.urgencies()
        return urgency_ref(self.chunk.urgency_id, urgencies)

    def _project_fields(self) -> ProjectLabelFields:
        """The chunk's project labels: from the injected projects, else one read of its own project."""
        project_id = self.chunk.project_id
        if project_id is None:
            return project_label_fields(None, None)
        if self.projects is not None:
            return project_label_fields(project_id, self.projects.get(project_id))
        return project_label_fields(project_id, self.assembler.project(project_id))

    def _delivery(self) -> DeliveryRead:
        return self.delivery if self.delivery is not None else self.assembler.delivery(self.chunk, self.facts)

    @staticmethod
    def _delivery_fields(delivery: DeliveryRead) -> DeliveryWireFields:
        return {
            "open_prs": [PrView(repo=p.repo, number=p.number, url=p.url) for p in delivery.open_prs],
            "closed_prs": [PrView(repo=p.repo, number=p.number, url=p.url) for p in delivery.closed_prs],
            "awaiting_external_merge": delivery.awaiting_external_merge,
            "landed_repos": [
                LandedRepoView(repo=r.repo, commit_hash=r.commit_hash, url=r.url) for r in delivery.landed_repos
            ],
            "landed": delivery.landed,
        }

    def _resolved_route(self) -> Route | None:
        """The chunk's route: the injected value if one was given, otherwise fetched lazily
        via :meth:`ChunkViewAssembler.route_of`."""
        if self.route is not _ROUTE_NOT_INJECTED:
            return self.route
        return self.assembler.route_of(self.chunk.chunk_id)

    def _runner_names(self, runner_ids: Iterable[str | None]) -> Mapping[str, str]:
        """The registered names of the runners this render shows: the injected map, else one
        ``names_for`` read over just ``runner_ids`` (none at all when every id is ``None``)."""
        if self.runner_names is not None:
            return self.runner_names
        return self.assembler.runner_names(runner_id for runner_id in runner_ids if runner_id is not None)

    def _resolved_live_holders(self) -> dict[WorkRef, str]:
        if self.live_holders is not _LIVE_HOLDERS_NOT_INJECTED:
            return self.live_holders
        return self.assembler.live_holders(self.chunk.work_refs)

    def summary(self) -> ChunkSummary:
        """The derived fleet-list row — rendered both by the list read and by
        every transition verb, from the same facts (``canon:one-owner``)."""
        node_id, node_name = self.current_node()
        status = self.facts.status()
        # A terminal chunk reads unrouted regardless of injection; on the
        # lazy path the guard also spares it the `route_of` query.
        if not holds_claim(status):
            route = None
        elif self.route is not _ROUTE_NOT_INJECTED:
            route = self.route
        else:
            route = self.assembler.route_of(self.chunk.chunk_id)
        runner_id = route.runner_id if route is not None else None
        completed_at = self.facts.completed_at()
        return ChunkSummary(
            chunk_id=self.chunk.chunk_id,
            graph_id=self.chunk.graph_id,
            status=status,
            terminal=status in TERMINAL_STATUSES,
            promotable=is_promotable(self.facts),
            current_node_id=node_id,
            current_node_name=node_name,
            work_refs=self.pointer_views(),
            default_model=list(self.chunk.default_model),
            default_effort=self.chunk.default_effort,
            default_harnesses=list(self.chunk.default_harnesses),
            runner_id=runner_id,
            workspace_id=route.workspace_id if route is not None else None,
            runner_name=self._runner_names([runner_id]).get(runner_id) if runner_id is not None else None,
            environment_count=len(route.environment_ids) if route is not None else 0,
            cost=self.usage_total(),
            completed_at=iso_utc(completed_at) if completed_at is not None else None,
            blocked=self.blocked,
            flow_places=self._flow_places(),
            **self._delivery_fields(self._delivery()),
            **self._project_fields(),
            graph_name=self.names.graph_name(self.chunk.graph_id),
            urgency=self.urgency(),
            graph_progress=[] if status in TERMINAL_STATUSES else self._graph_progress(node_id),
            latest_bounce=bounces[-1] if (bounces := self._bounces()) else None,
            bounce_count=self.facts.bounce_count(),
        )

    def _graph_progress(self, current_node_id: str | None) -> list[GraphProgressNodeView]:
        """The pinned graph's nodes read against the chunk's visits — its transitions and its migrations, each end
        named in the graph it happened in; empty when the pinned graph is unresolvable."""
        graph = self.names.graph(self.chunk.graph_id)
        if graph is None:
            return []
        visits = [
            NodeVisit(
                epoch=t.epoch,
                from_name=self.names.node_name(t.graph_id, t.from_node_id),
                to_name=self.names.node_name(t.graph_id, t.to_node_id),
            )
            for t in self.facts.transitions
        ] + [
            NodeVisit(
                epoch=m.epoch,
                from_name=self.names.node_name(m.from_graph_id, m.from_node_id),
                to_name=self.names.node_name(m.to_graph_id, m.landed_node_id),
            )
            for m in self.facts.migrations
        ]
        return [
            GraphProgressNodeView(node_id=node.node_id, name=node.name, state=node.state)
            for node in node_progress(graph, visits, current_node_id)
        ]

    def current_node(self) -> tuple[str | None, str | None]:
        """The chunk's current node as ``(id, name)`` — the newest transition's target, or the
        pinned graph's entry node before the first transition (a nicer board value than ``None``).
        The name rides along so the board is legible without reassembly."""
        node_id = self.facts.current_node_id() or self.names.entry_node_id(self.chunk.graph_id)
        return node_id, self.names.node_name(self.chunk.graph_id, node_id)

    def pointer_views(self) -> list[WorkRefView]:
        """Each pointer with its board-legible label and browser URL. The label renders under the source's current
        slug, and falls back to ``{slug}#{ref}`` when no adapter is built for the source; the URL is null then. Each
        resolves to its own binding by key, so a chunk's pointers need not all share one source. Liveness resolves
        via :meth:`_resolved_live_holders`'s one bulk call."""
        holders = self._resolved_live_holders()
        sources = self.sources or self.assembler.source_bindings(p.source for p in self.chunk.work_refs)
        views: list[WorkRefView] = []
        for p in self.chunk.work_refs:
            source = sources.get(p.source)
            views.append(
                WorkRefView(
                    source=p.source,
                    ref=p.ref,
                    label=sources.label(p),
                    web_url=source.web_url(p, live_holder=holders.get(p)) if source is not None else None,
                )
            )
        return views

    def usage_total(self) -> ChunkUsageTotalView:
        return usage_total_view(self.facts.usage_total())

    def detail(self) -> ChunkDetail:
        node_id, node_name = self.current_node()
        graph_created_at = self.names.created_at(self.chunk.graph_id)
        artifacts = self.assembler.artifacts(self.chunk.chunk_id)
        history = ChunkHistoryView(self.facts, self.names)
        status = self.facts.status()
        route = self._resolved_route()
        decision = self.assembler.decision(self.chunk.chunk_id)
        questions = self.assembler.questions(self.chunk.chunk_id)
        # One read names every runner the detail shows: the route's, the gate's, each asker's.
        runner_names = self._runner_names(
            [
                route.runner_id if route is not None else None,
                decision.imposed_by_runner_id if decision is not None else None,
                *(question.runner_id for question in questions),
            ]
        )
        project = self._project_fields()
        return ChunkDetail(
            chunk_id=self.chunk.chunk_id,
            graph_id=self.chunk.graph_id,
            graph_name=self.names.graph_name(self.chunk.graph_id),
            graph_created_at=iso_utc(graph_created_at) if graph_created_at is not None else None,
            status=status,
            current_node_id=node_id,
            current_node_name=node_name,
            pausable=verb_legal_from(ChunkVerb.PAUSE, status),
            status_if_paused=self.facts.status_if_paused(),
            completable=not is_completion_replay(self.facts),
            deletable=verb_legal_from(ChunkVerb.DELETE, status),
            delete_refusal=self.delete_refusal,
            promotable=is_promotable(self.facts),
            graph_editable=is_graph_editable(self.facts),
            terminal=status in TERMINAL_STATUSES,
            current_node_terminal=node_id == RESERVED_TERMINAL,
            latest_epoch=self.facts.latest_epoch(),
            work_refs=self.pointer_views(),
            default_model=list(self.chunk.default_model),
            default_effort=self.chunk.default_effort,
            default_harnesses=list(self.chunk.default_harnesses),
            intended_migration=self.intended_migration(),
            urgency=self.urgency(),
            route=self._route(route, runner_names),
            escalation=self._escalation(),
            pause=self._pause(),
            blocked=self.blocked,
            neighborhood=self.neighborhood
            if self.neighborhood is not None
            else ChunkNeighborhoodView(prerequisites=[], dependents=[]),
            decision=to_decision_view(decision, runner_names, project) if decision is not None else None,
            history=history.transitions(),
            migrations=history.migrations(),
            restarts=history.restarts(),
            resolutions=self._resolutions(),
            requeues=history.requeues(),
            artifacts=self._artifacts(artifacts),
            questions=[
                question_view(
                    question, runner_names, project, superseded_by_restart=self.facts.restarted_past(question.epoch)
                )
                for question in questions
            ],
            **self._delivery_fields(self._delivery()),
            repository_targets=self.assembler.repository_targets(self.chunk),
            cost=self.usage_total(),
            usage=self._usage_history(),
            pending=self._pending(),
            bounces=self._bounces(),
            flow_places=self._flow_places(),
            # The whole flow history, not its newest fact: the board derives wait poll counts and first/last time
            # ranges, landing attempts, the elapsed span and each repository's outcome from the complete sequence.
            # The read grows with this chunk's history, repeated waits included — even one submission can wait many
            # times — so it sits outside the page-bounded rule; no detail-load slowdown has been shown.
            flow_record=[fact_view(fact) for fact in self.assembler.flow_record(self.chunk.chunk_id)],
            **project,
        )

    @staticmethod
    def _route(route: Route | None, runner_names: Mapping[str, str]) -> RouteView | None:
        if route is None:
            return None
        return RouteView(
            runner_id=route.runner_id,
            runner_name=runner_names.get(route.runner_id),
            workspace_id=route.workspace_id,
            environment_ids=route.environment_ids,
        )

    def _resolutions(self) -> list[ResolutionView]:
        """The chunk's gate resolutions oldest-first — one per-chunk read, the single-chunk detail's own."""
        return [
            ResolutionView(
                decision_id=d.decision_id,
                node_id=d.node_id,
                node_name=d.node_name,
                epoch=d.epoch,
                choice=d.choice,
                resolved_by=d.resolved_by,
                resolved_at=iso_utc(d.resolved_at),
                overrode_red_checks=d.overrode_red_checks,
                note=d.note,
            )
            for d in self.assembler.resolutions(self.chunk.chunk_id)
        ]

    def _escalation(self) -> ChunkEscalationView | None:
        escalation = self.facts.open_escalation()
        if escalation is None:
            return None
        return ChunkEscalationView(
            epoch=escalation.epoch,
            takeover_command=escalation.takeover_command,
            wrapped_takeover_command=escalation.wrapped_takeover_command,
            cause=escalation.cause,
            detail=escalation.detail,
        )

    def _pause(self) -> PauseView | None:
        return pause_view(self.facts.open_pause())

    def _pending(self) -> PendingView | None:
        """Reifies a full :class:`Graph` because the poll policy it needs lives only on a
        :class:`Node`, not the :class:`GraphSummary`/name projection :attr:`names`
        otherwise resolves through."""
        pending = self.facts.hub_node_pending()
        if pending is None or self.facts.open_escalation() is not None:
            return None
        graph = self.assembler.graph(self.chunk.graph_id)
        node = graph.node_by_id(pending.node_id) if graph is not None else None
        if node is None:
            return None
        return PendingView(
            node_name=node.name,
            next_poll_at=iso_utc(PollPolicy.of(node).due_at(pending)),
            kind=open_value(WaitKind, pending.kind),
            since=iso_utc(
                self.facts.hub_node_pending_since(node_id=pending.node_id, epoch=pending.epoch) or pending.polled_at
            ),
        )

    def intended_migration(self) -> IntendedMigrationView | None:
        """The chunk's standing migration intent as a view, or ``None`` when no
        intent is set."""
        intent = self.chunk.intended_migration
        if intent is None:
            return None
        return IntendedMigrationView(
            mode=intent.mode,
            graph_id=intent.graph_id,
            graph_name=self.names.graph_name(intent.graph_id),
            node_name=intent.node_name,
        )

    def _usage_history(self) -> list[ChunkUsageView]:
        """The chunk's per-node-step usage facts, oldest first."""
        return [
            ChunkUsageView(
                node_id=u.node_id,
                epoch=u.epoch,
                kind=open_value(UsageKind, u.kind),
                model=u.model,
                input_tokens=u.input_tokens,
                output_tokens=u.output_tokens,
                cache_read_tokens=u.cache_read_tokens,
                cache_create_tokens=u.cache_create_tokens,
                cost_usd=u.cost_usd,
                harness_id=u.harness_id,
                harness_version=u.harness_version,
                estimated_cost_usd=u.estimated_cost_usd,
                cost_partial=u.cost_partial(),
                runner_id=u.runner_id,
            )
            for u in sorted(self.facts.usage, key=lambda u: u.recorded_at)
        ]

    def _bounces(self) -> list[BounceView]:
        """The chunk's bounces, oldest first, each marked with whether its turn withdrew its submission — one read of
        the chunk's submissions, only when it has bounced, unless the caller injected its own batched read."""
        bounces = sorted(self.facts.bounces, key=lambda b: b.recorded_at)
        if not bounces:
            submissions: list[SubmissionRecord] = []
        elif self.submissions is not None:
            submissions = self.submissions.get(self.chunk.chunk_id, [])
        else:
            submissions = self.assembler.submissions(self.chunk.chunk_id)
        return [
            BounceView(
                cause=b.cause,
                envelope=b.envelope,
                recorded_at=iso_utc(b.recorded_at),
                withdrawn=bounce_withdrew(b, submissions),
                rework=bounce_is_rework(b, submissions),
            )
            for b in bounces
        ]

    def _artifacts(self, rows: list[StoredArtifact]) -> list[ArtifactView]:
        """The chunk's inline artifact store — every entry, with an asset's content and a
        git-commit's pinned reference surfaced; ordered by ``{node}.{name}.{epoch}``
        so a re-run's later-epoch entry follows its predecessors (append-only history)."""
        branch_link = self.assembler.branch_links(self.chunk, rows)
        views: list[ArtifactView] = []
        for row in sorted(rows, key=lambda r: (r.node_name, r.name, r.epoch)):
            artifact = row.artifact
            artifact_id = Id.parse(row.artifact_id)
            attached = artifact_id.minted_at if artifact_id is not None else None
            recorded_at = iso_utc(attached) if attached is not None else None
            if isinstance(artifact, GitCommitArtifact):
                views.append(
                    ArtifactView(
                        key=row.store_key,
                        kind=row.kind,
                        name=row.name,
                        node_id=row.node_id,
                        node_name=row.node_name,
                        epoch=row.epoch,
                        recorded_at=recorded_at,
                        produced_at=iso_utc(row.produced_at) if row.produced_at is not None else None,
                        repo=artifact.repo,
                        branch_name=artifact.branch_name,
                        commit_hash=artifact.commit_hash,
                        branch_url=branch_link(row, artifact),
                    )
                )
            else:
                views.append(
                    ArtifactView(
                        key=row.store_key,
                        kind=row.kind,
                        name=row.name,
                        node_id=row.node_id,
                        node_name=row.node_name,
                        epoch=row.epoch,
                        recorded_at=recorded_at,
                        produced_at=iso_utc(row.produced_at) if row.produced_at is not None else None,
                        content=artifact.content,
                    )
                )
        return views


@dataclass(frozen=True)
class ChunkHistoryView:
    """A chunk's path through its graphs, rendered from facts and a resolver alone."""

    facts: ChunkFacts
    names: GraphNames

    def transitions(self) -> list[TransitionView]:
        """The chunk's transitions oldest-first.

        Each edge's node ids resolve against *the graph the transition happened in*,
        keyed by ``TransitionFact.graph_id`` — not the chunk's current pin (pinned by
        ``tests/unit/hub/test_transition_graph_provenance.py``)."""
        return [
            TransitionView(
                from_node_id=t.from_node_id,
                from_node_name=self.names.node_name(t.graph_id, t.from_node_id),
                to_node_id=t.to_node_id,
                to_node_name=self.names.node_name(t.graph_id, t.to_node_id),
                choice_name=t.choice_name,
                epoch=t.epoch,
                recorded_at=iso_utc(t.recorded_at),
                graph_id=t.graph_id,
                graph_name=self.names.graph_name(t.graph_id),
                reason=t.reason,
            )
            for t in self.facts.transition_history()
        ]

    def restarts(self) -> list[RestartView]:
        """The chunk's operator restarts oldest-first.

        Each end resolves against its own graph the way :meth:`migrations` does, so a move that
        crossed one degrades neither side to a raw id; unset, ``from_graph`` is ``graph_id``."""
        return [
            RestartView(
                from_node_id=r.from_node_id,
                from_node_name=self.names.node_name(r.from_graph_id or r.graph_id, r.from_node_id),
                from_graph_id=r.from_graph_id,
                from_graph_name=self.names.graph_name(r.from_graph_id),
                to_node_id=r.to_node_id,
                to_node_name=self.names.node_name(r.graph_id, r.to_node_id),
                graph_id=r.graph_id,
                graph_name=self.names.graph_name(r.graph_id),
                epoch=r.epoch,
                restarted_by=r.restarted_by,
                decision_id=r.decision_id,
                recorded_at=iso_utc(r.recorded_at),
                note=r.note,
            )
            for r in self.facts.restart_history()
        ]

    def requeues(self) -> list[RequeueView]:
        """The chunk's hub requeues oldest-first."""
        return [
            RequeueView(requeued_at=iso_utc(r.requeued_at), requeued_by=r.requeued_by, note=r.note)
            for r in sorted(self.facts.requeues, key=lambda r: r.requeued_at)
        ]

    def migrations(self) -> list[MigrationView]:
        """The chunk's cross-graph migration steps oldest-first.

        Each step names the graph it left and the graph it re-pinned to: ``from_node``
        resolves against the ``from_graph``, ``landed_node`` against the ``to_graph`` — each
        side's own graph, so neither degrades to a raw id when the two differ."""
        return [
            MigrationView(
                from_node_id=m.from_node_id,
                from_node_name=self.names.node_name(m.from_graph_id, m.from_node_id),
                from_graph_id=m.from_graph_id,
                from_graph_name=self.names.graph_name(m.from_graph_id),
                to_graph_id=m.to_graph_id,
                to_graph_name=self.names.graph_name(m.to_graph_id),
                landed_node_id=m.landed_node_id,
                landed_node_name=self.names.node_name(m.to_graph_id, m.landed_node_id),
                choice_name=m.choice_name,
                model=m.model,
                source=m.source,
                epoch=m.epoch,
                recorded_at=iso_utc(m.recorded_at),
            )
            for m in sorted(self.facts.migrations, key=lambda m: (m.recorded_at, m.epoch))
        ]
