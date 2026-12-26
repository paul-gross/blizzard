"""Rendering one chunk as the rows and aggregates the board reads."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from functools import partial
from typing import Final, TypedDict

from winter_fleet.foundation.bounce_causes import BounceCause
from winter_fleet.foundation.chunk_status import TERMINAL_STATUSES
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.foundation.repository_history import RepositoryHistory
from winter_fleet.foundation.roles import dto
from winter_fleet.hub.api import problems
from winter_fleet.hub.api.chunk_audience import ChunkAudience
from winter_fleet.hub.api.flow_places import FlowLineReads
from winter_fleet.hub.api.graph_names import GraphNames, GraphNaming
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.api.project_label_fields import ProjectLabelFields, project_label_fields
from winter_fleet.hub.api.runner_withheld import summary_without_runner
from winter_fleet.hub.api.urgency_refs import urgency_ref
from winter_fleet.hub.api.usernames import Usernames, username_of, username_or_none
from winter_fleet.hub.domain.artifact.model import GitCommitArtifact, StoredArtifact
from winter_fleet.hub.domain.chunk.delivery_read import DeliveryRead, DeliverySources
from winter_fleet.hub.domain.chunk.dependencies import BlockedMarking, derive_blocked_prerequisites
from winter_fleet.hub.domain.chunk.ingest import IngestConflict
from winter_fleet.hub.domain.chunk.live_reads import LiveHolderReads
from winter_fleet.hub.domain.chunk.model import (
    Chunk,
    ChunkFacts,
    PauseFact,
    UsageTotal,
    WorkRef,
    holds_claim,
)
from winter_fleet.hub.domain.chunk.ports.artifacts import IReadChunkArtifactsRepository
from winter_fleet.hub.domain.chunk.ports.commit_links import ILandedCommitLinks
from winter_fleet.hub.domain.chunk.ports.dependencies import IReadChunkDependenciesRepository
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.route import IReadChunkRouteRepository
from winter_fleet.hub.domain.config.repositories import CommitOrigin, RepositoryId
from winter_fleet.hub.domain.delivery.declarations import declaring_chunks, delivery_declarations_for
from winter_fleet.hub.domain.delivery.flows import (
    SubmissionRecord,
    bounce_is_rework,
    bounce_withdrew,
)
from winter_fleet.hub.domain.delivery.ports.flows import IReadFlows
from winter_fleet.hub.domain.graph.model import IReadGraphRepository
from winter_fleet.hub.domain.graph.progress import NodeVisit, node_progress
from winter_fleet.hub.domain.operations.promote import is_promotable
from winter_fleet.hub.domain.projects.model import IReadProjectRepository, Project, ProjectId
from winter_fleet.hub.domain.projects.repo_config import ProjectRepoConfig, ProjectRepoConfigs, chunk_repository_targets
from winter_fleet.hub.domain.projects.targets import BranchTarget, ChunkTargets, TargetChunk, Targets
from winter_fleet.hub.domain.runners.registration import IReadRunnerRegistry
from winter_fleet.hub.domain.runners.route import Route
from winter_fleet.hub.domain.urgency.model import Urgency, UrgencyId
from winter_fleet.hub.domain.urgency.services import UrgencyReading
from winter_fleet.hub.forge.origin_links import origin_links
from winter_fleet.hub.work_sources.source import IWorkSourceBindings, IWorkSourceRegistry
from winter_fleet.wire.chunk import (
    BlockedView,
    BounceView,
    ChunkRepositoryTargetView,
    ChunkSummary,
    ChunkUsageTotalView,
    GraphProgressNodeView,
    IntendedMigrationView,
    LandedRepoView,
    MigrationView,
    PauseView,
    PrView,
    RequeueView,
    RestartView,
    TransitionView,
    WorkRefView,
)
from winter_fleet.wire.flow import ChunkFlowPlaceView
from winter_fleet.wire.urgency import UrgencyRef
from winter_fleet.wire.vocabulary import open_value


class _RouteNotInjected(Enum):
    """The type of :data:`_ROUTE_NOT_INJECTED` — a single-member enum, not a plain class, so
    ``is``/``is not`` narrows the ``Route | None | _RouteNotInjected`` union for pyright."""

    TOKEN = 0


#: :class:`ChunkView`'s default route, distinct from an *injected* ``None``.
_ROUTE_NOT_INJECTED: Final = _RouteNotInjected.TOKEN


def pause_view(pause: PauseFact | None, names: Usernames) -> PauseView | None:
    """The one place a :class:`PauseFact` becomes a :class:`PauseView` — every wire shape
    carrying pause state calls through here, so they stay in agreement by construction. ``by`` is the pauser's
    current username out of ``names``."""
    return PauseView(by=username_of(names, pause.set_by), set_at=iso_utc(pause.set_at)) if pause is not None else None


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
    :func:`~winter_fleet.hub.domain.chunk.dependencies.derive_blocked_prerequisites` reaches through,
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
    landed_count: int
    landing_total: int
    no_code_repos: list[str]


class ChunkViewAssembler:
    """Builds each :class:`ChunkView`, owning every port a chunk's summary row renders from — the chunk's reads and
    edges, graphs, urgencies, project and delivery records, runner names, work sources, and the flow reads its places
    and bounces come from. A view reads lazily through these methods; no caller reaches a port. ``audience`` is who
    the views are for: every port but the flow line's is already kept to the projects they see."""

    def __init__(
        self,
        facts: IReadChunkFactsRepository,
        route: IReadChunkRouteRepository,
        holders: LiveHolderReads,
        artifacts: IReadChunkArtifactsRepository,
        dependencies: IReadChunkDependenciesRepository,
        graphs: IReadGraphRepository,
        urgency_reading: UrgencyReading,
        projects: IReadProjectRepository,
        repo_configs: ProjectRepoConfigs,
        chunk_targets: ChunkTargets,
        commit_links: ILandedCommitLinks,
        registry: IReadRunnerRegistry,
        work_sources: IWorkSourceRegistry,
        flows: IReadFlows,
        lines: FlowLineReads,
        audience: ChunkAudience,
    ) -> None:
        self._facts = facts
        self._route = route
        self._holders = holders
        self._artifacts = artifacts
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
        self._lines = lines
        self._audience = audience

    @property
    def audience(self) -> ChunkAudience:
        return self._audience

    def view(
        self,
        chunk: Chunk,
        *,
        names: GraphNames | None = None,
        blocked: BlockedView | None = None,
        facts: ChunkFacts | None = None,
    ) -> ChunkView:
        """One chunk's view. ``facts`` hands in the chunk's own facts a caller already loaded; omitted, this
        loads them."""
        return ChunkView(
            assembler=self,
            chunk=chunk,
            facts=facts if facts is not None else (self._facts.load_facts(chunk.chunk_id) or ChunkFacts(minted=True)),
            names=names or GraphNames(self._graphs),
            blocked=blocked,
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
        confined = self._audience.confined
        elsewhere: frozenset[str] = frozenset()
        if confined is not None:
            page_statuses = {
                chunk_id: statuses.get(chunk_id, ChunkFacts(minted=True).status()) for chunk_id in page_ids
            }
            elsewhere = confined.hidden.waiting(page_statuses, edges)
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
        # The page's urgencies, retired ones included — one batched read, narrowed to the page.
        urgencies = self._urgency_reading.get_many({c.urgency_id for c in chunks if c.urgency_id is not None})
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
                blocked_elsewhere=chunk.chunk_id in elsewhere,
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
        return self._lines.chunk_places(chunk_ids)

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

    def submissions(self, chunk_id: str) -> list[SubmissionRecord]:
        return self._flows.submissions_of(chunk_id)


def delivery_fields(delivery: DeliveryRead) -> DeliveryWireFields:
    """A delivery read's wire fields, as every chunk shape carrying them renders them."""
    return {
        "open_prs": [PrView(repo=p.repo, number=p.number, url=p.url) for p in delivery.open_prs],
        "closed_prs": [PrView(repo=p.repo, number=p.number, url=p.url) for p in delivery.closed_prs],
        "awaiting_external_merge": delivery.awaiting_external_merge,
        "landed_repos": [
            LandedRepoView(repo=r.repo, commit_hash=r.commit_hash, url=r.url) for r in delivery.landed_repos
        ],
        "landed": delivery.landed,
        "landed_count": delivery.landing.landed,
        "landing_total": delivery.landing.total,
        "no_code_repos": list(delivery.no_code_repos),
    }


def current_node(chunk: Chunk, facts: ChunkFacts, names: GraphNaming) -> tuple[str | None, str | None]:
    """The chunk's current node as ``(id, name)`` — the newest transition's target, or the pinned graph's entry node
    before the first transition (a nicer board value than ``None``). The name rides along so the board is legible
    without reassembly."""
    node_id = facts.current_node_id() or names.entry_node_id(chunk.graph_id)
    return node_id, names.node_name(chunk.graph_id, node_id)


def pointer_views(
    work_refs: Sequence[WorkRef], sources: IWorkSourceBindings, holders: Mapping[WorkRef, str]
) -> list[WorkRefView]:
    """Each pointer with its board-legible label and browser URL. The label renders under the source's current slug,
    and falls back to ``{slug}#{ref}`` when no adapter is built for the source; the URL is null then. Each resolves to
    its own binding by key, so a chunk's pointers need not all share one source; ``holders`` is each pointer's live
    holder."""
    views: list[WorkRefView] = []
    for p in work_refs:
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


def intended_migration_view(chunk: Chunk, names: GraphNaming) -> IntendedMigrationView | None:
    """The chunk's standing migration intent as a view, or ``None`` when no intent is set."""
    intent = chunk.intended_migration
    if intent is None:
        return None
    return IntendedMigrationView(
        mode=intent.mode,
        graph_id=intent.graph_id,
        graph_name=names.graph_name(intent.graph_id),
        node_name=intent.node_name,
    )


def bounce_views(facts: ChunkFacts, submissions: Sequence[SubmissionRecord]) -> list[BounceView]:
    """The chunk's bounces, oldest first, each marked with whether its turn withdrew its submission, read against the
    chunk's ``submissions``."""
    return [
        BounceView(
            cause=open_value(BounceCause, b.cause),
            envelope=b.envelope,
            recorded_at=iso_utc(b.recorded_at),
            withdrawn=bounce_withdrew(b, submissions),
            rework=bounce_is_rework(b, submissions),
        )
        for b in sorted(facts.bounces, key=lambda b: b.recorded_at)
    ]


def no_branch_link(_row: StoredArtifact, _commit: GitCommitArtifact) -> str | None:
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
            history=open_value(RepositoryHistory, target.history),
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
    minted_at = chunk.minted_at

    def link(row: StoredArtifact, commit: GitCommitArtifact) -> str | None:
        origin = CommitOrigin.of(commit.forge or None, commit.repo or row.name)
        resolved = origin_links(origin, records, config, minted_at=minted_at, linked=linked)
        return resolved[1].branch_url(resolved[0], commit.branch_name) if resolved is not None else None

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
    #: Whether the chunk waits on one its reader cannot see; ``False`` when the view's builder derived none.
    blocked_elsewhere: bool = False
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
        """The derived fleet-list row — rendered both by the list read and by every transition verb, from the same
        facts (``canon:one-owner``) — naming where the chunk runs only to an audience told of runners."""
        summary = self._summary()
        return summary if self.assembler.audience.names_runners else summary_without_runner(summary)

    def _summary(self) -> ChunkSummary:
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
            environments_wanted=self.chunk.environments_wanted,
            cost=self.usage_total(),
            completed_at=iso_utc(completed_at) if completed_at is not None else None,
            blocked=self.blocked,
            blocked_elsewhere=self.blocked_elsewhere,
            flow_places=self._flow_places(),
            **delivery_fields(self._delivery()),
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
            GraphProgressNodeView(node_id=node.node_id, name=node.name, state=node.state, executor=node.executor)
            for node in node_progress(graph, visits, current_node_id)
        ]

    def current_node(self) -> tuple[str | None, str | None]:
        """The chunk's current node (:func:`current_node`)."""
        return current_node(self.chunk, self.facts, self.names)

    def pointer_views(self) -> list[WorkRefView]:
        """Each pointer's view (:func:`pointer_views`); liveness resolves via :meth:`_resolved_live_holders`'s one bulk
        call."""
        holders = self._resolved_live_holders()
        sources = self.sources or self.assembler.source_bindings(p.source for p in self.chunk.work_refs)
        return pointer_views(self.chunk.work_refs, sources, holders)

    def usage_total(self) -> ChunkUsageTotalView:
        return usage_total_view(self.facts.usage_total())

    def intended_migration(self) -> IntendedMigrationView | None:
        """The chunk's standing migration intent (:func:`intended_migration_view`)."""
        return intended_migration_view(self.chunk, self.names)

    def _bounces(self) -> list[BounceView]:
        """The chunk's bounces (:func:`bounce_views`) — one read of the chunk's submissions, only when it has bounced,
        unless the caller injected its own batched read."""
        if not self.facts.bounces:
            submissions: Sequence[SubmissionRecord] = []
        elif self.submissions is not None:
            submissions = self.submissions.get(self.chunk.chunk_id, [])
        else:
            submissions = self.assembler.submissions(self.chunk.chunk_id)
        return bounce_views(self.facts, submissions)


@dto
@dataclass(frozen=True)
class ChunkHistoryView:
    """A chunk's path through its graphs, rendered from facts and a resolver alone."""

    facts: ChunkFacts
    names: GraphNaming
    #: The current username of each person the history names, by user id.
    people: Usernames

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
                restarted_by=username_of(self.people, r.restarted_by),
                decision_id=r.decision_id,
                recorded_at=iso_utc(r.recorded_at),
                note=r.note,
            )
            for r in self.facts.restart_history()
        ]

    def requeues(self) -> list[RequeueView]:
        """The chunk's hub requeues oldest-first."""
        return [
            RequeueView(
                requeued_at=iso_utc(r.requeued_at),
                requeued_by=username_or_none(self.people, r.requeued_by),
                note=r.note,
            )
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
