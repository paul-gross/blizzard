"""One chunk's detail aggregate: every value it renders, loaded once on one read unit, then rendered from those values
alone."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from winter_fleet.foundation.chunk_status import TERMINAL_STATUSES, ChunkDeleteRefusal, ChunkStatus
from winter_fleet.foundation.ids import Id
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.foundation.roles import dto
from winter_fleet.foundation.usage_kind import UsageKind
from winter_fleet.foundation.wait_kinds import WaitKind
from winter_fleet.hub.api.chunk_audience import ChunkAudience
from winter_fleet.hub.api.chunk_views import (
    ChunkHistoryView,
    blocked_view,
    bounce_views,
    branch_links,
    current_node,
    delivery_fields,
    intended_migration_view,
    no_branch_link,
    pause_view,
    pointer_views,
    repository_target_views,
    usage_total_view,
)
from winter_fleet.hub.api.decisions import to_decision_view
from winter_fleet.hub.api.flow_places import FlowLineReads, LineKnown, fact_view
from winter_fleet.hub.api.graph_names import GraphNames, ResolvedGraphNames
from winter_fleet.hub.api.project_label_fields import project_label_fields
from winter_fleet.hub.api.questions import question_view
from winter_fleet.hub.api.runner_withheld import detail_without_runner
from winter_fleet.hub.api.urgency_refs import urgency_ref
from winter_fleet.hub.api.usernames import Usernames, username_of, usernames
from winter_fleet.hub.auth.users import IReadUserRepository
from winter_fleet.hub.domain.artifact.model import GitCommitArtifact, StoredArtifact
from winter_fleet.hub.domain.chunk.delivery_read import DeliveryRead, DeliverySources
from winter_fleet.hub.domain.chunk.dependencies import (
    ChunkNeighbor,
    HiddenNeighbors,
    derive_blocked_prerequisites,
    derive_chunk_neighborhood,
)
from winter_fleet.hub.domain.chunk.live_reads import LiveHolderReads
from winter_fleet.hub.domain.chunk.model import (
    Chunk,
    ChunkFacts,
    ChunkVerb,
    DependencyEdge,
    GateDecision,
    GateResolution,
    NodeQuestion,
    WorkRef,
    verb_legal_from,
)
from winter_fleet.hub.domain.chunk.ports.artifacts import IReadChunkArtifactsRepository
from winter_fleet.hub.domain.chunk.ports.commit_links import ILandedCommitLinks
from winter_fleet.hub.domain.chunk.ports.decisions import IReadChunkDecisionsRepository
from winter_fleet.hub.domain.chunk.ports.dependencies import IReadChunkDependenciesRepository
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.questions import IReadChunkQuestionsRepository
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.chunk.ports.route import IReadChunkRouteRepository
from winter_fleet.hub.domain.chunk.ports.runner_requeues import IReadChunkRunnerRequeuesRepository, RunnerRequeueNote
from winter_fleet.hub.domain.delivery.declarations import delivery_declarations_for
from winter_fleet.hub.domain.delivery.flows import FlowFact, PollPolicy, SubmissionRecord
from winter_fleet.hub.domain.delivery.node_defaults import HubNodeDefaults, LiveNodeDefaults
from winter_fleet.hub.domain.delivery.ports.flows import IReadFlows, IReadFlowViews
from winter_fleet.hub.domain.graph.model import RESERVED_TERMINAL, Graph, GraphSummary, IReadGraphRepository
from winter_fleet.hub.domain.kernel.transactions import IHubReadUnits, ReadTransaction
from winter_fleet.hub.domain.operations.complete import is_completion_replay
from winter_fleet.hub.domain.operations.delete import delete_refusal, dependent_chunk_ids
from winter_fleet.hub.domain.operations.edit import is_graph_editable
from winter_fleet.hub.domain.operations.promote import is_promotable
from winter_fleet.hub.domain.projects.model import IReadProjectRepository, Project
from winter_fleet.hub.domain.projects.repo_config import ProjectRepoConfig, ProjectRepoConfigs
from winter_fleet.hub.domain.projects.targets import ChunkTargets, Targets
from winter_fleet.hub.domain.runners.registration import IReadRunnerRegistry
from winter_fleet.hub.domain.runners.route import Route
from winter_fleet.hub.domain.urgency.model import Urgency, UrgencyId
from winter_fleet.hub.domain.urgency.services import UrgencyReading
from winter_fleet.hub.work_sources.source import IWorkSourceRegistry
from winter_fleet.wire.chunk import (
    ArtifactView,
    BlockedView,
    ChunkDetail,
    ChunkEscalationView,
    ChunkNeighborhoodView,
    ChunkNeighborView,
    ChunkUsageView,
    PendingView,
    ResolutionView,
    RouteView,
    RunnerRequeueView,
    WorkRefView,
)
from winter_fleet.wire.flow import ChunkFlowPlaceView
from winter_fleet.wire.vocabulary import open_value


@dto
@dataclass(frozen=True)
class ChunkDetailInputs:
    """Every value one chunk's detail renders from, read on one read unit — the work refs' labels and addresses
    excepted, which resolve through their sources' configuration once that unit has closed."""

    #: Whether the detail's reader is told of runners.
    names_runners: bool
    chunk: Chunk
    facts: ChunkFacts
    #: The summaries and node names of every graph the chunk's history names, by graph id.
    graph_summaries: Mapping[str, GraphSummary]
    node_names: Mapping[str, Mapping[str, str]]
    #: The chunk's pinned graph, read only while a hub node's poll is pending and no escalation is open.
    pending_graph: Graph | None
    #: The hub's node defaults as the load read them, which a pending node's unauthored cadence falls back to.
    node_defaults: HubNodeDefaults
    blocked: BlockedView | None
    blocked_elsewhere: bool
    neighborhood: ChunkNeighborhoodView
    delete_refusal: ChunkDeleteRefusal | None
    #: Each work ref with its resolved label and web address, in the chunk's order.
    work_refs: Sequence[WorkRefView]
    route: Route | None
    #: The names of the runners the detail shows — the route's, the gate's, each asker's and runner requeuer's — by id.
    runner_names: Mapping[str, str]
    decision: GateDecision | None
    resolutions: Sequence[GateResolution]
    #: The notes left with the chunk's runner requeues, oldest first.
    runner_requeues: Sequence[RunnerRequeueNote]
    questions: Sequence[NodeQuestion]
    artifacts: Sequence[StoredArtifact]
    project: Project | None
    urgencies: Mapping[UrgencyId, Urgency]
    delivery: DeliveryRead
    captured: Targets
    #: The chunk's project's repository config, its captured repositories' records included.
    repo_config: ProjectRepoConfig
    #: The chunk's submissions, read only when it has bounced.
    submissions: Sequence[SubmissionRecord]
    flow_places: Sequence[ChunkFlowPlaceView]
    flow_record: Sequence[FlowFact]
    #: The current username of each person the detail names — pauser, restarters, requeuers, resolvers, answerers.
    people: Usernames


@dto
@dataclass(frozen=True)
class _DetailRead:
    """What one read unit yields: each work ref's live holder, and every part of :class:`ChunkDetailInputs` but the
    work refs' views, which resolve once the unit has closed."""

    holders: dict[WorkRef, str]
    chunk: Chunk
    facts: ChunkFacts
    #: The summaries and node names of every graph the chunk's history names, by graph id.
    graph_summaries: Mapping[str, GraphSummary]
    node_names: Mapping[str, Mapping[str, str]]
    #: The chunk's pinned graph, read only while a hub node's poll is pending and no escalation is open.
    pending_graph: Graph | None
    blocked: BlockedView | None
    blocked_elsewhere: bool
    neighborhood: ChunkNeighborhoodView
    delete_refusal: ChunkDeleteRefusal | None
    route: Route | None
    #: The names of the runners the detail shows — the route's, the gate's, each asker's and runner requeuer's — by id.
    runner_names: Mapping[str, str]
    decision: GateDecision | None
    resolutions: Sequence[GateResolution]
    #: The notes left with the chunk's runner requeues, oldest first.
    runner_requeues: Sequence[RunnerRequeueNote]
    questions: Sequence[NodeQuestion]
    artifacts: Sequence[StoredArtifact]
    project: Project | None
    urgencies: Mapping[UrgencyId, Urgency]
    delivery: DeliveryRead
    captured: Targets
    #: The chunk's project's repository config, its captured repositories' records included.
    repo_config: ProjectRepoConfig
    #: The chunk's submissions, read only when it has bounced.
    submissions: Sequence[SubmissionRecord]
    flow_places: Sequence[ChunkFlowPlaceView]
    flow_record: Sequence[FlowFact]


class ChunkDetailLoader:
    """Loads one chunk's :class:`ChunkDetailInputs`: every chunk-data read on one read unit, each optional read made
    only when a value already read calls for it, and the work-source bindings resolved after the unit closes."""

    def __init__(
        self,
        units: IHubReadUnits,
        records: IReadChunkRecordRepository,
        facts: IReadChunkFactsRepository,
        dependencies: IReadChunkDependenciesRepository,
        holders: LiveHolderReads,
        route: IReadChunkRouteRepository,
        artifacts: IReadChunkArtifactsRepository,
        decisions: IReadChunkDecisionsRepository,
        questions: IReadChunkQuestionsRepository,
        runner_requeues: IReadChunkRunnerRequeuesRepository,
        graphs: IReadGraphRepository,
        urgency_reading: UrgencyReading,
        projects: IReadProjectRepository,
        repo_configs: ProjectRepoConfigs,
        chunk_targets: ChunkTargets,
        commit_links: ILandedCommitLinks,
        registry: IReadRunnerRegistry,
        work_sources: IWorkSourceRegistry,
        flows: IReadFlows,
        flow_views: IReadFlowViews,
        lines: FlowLineReads,
        node_defaults: LiveNodeDefaults,
        users: IReadUserRepository,
        audience: ChunkAudience,
    ) -> None:
        self._units = units
        self._records = records
        self._facts = facts
        self._dependencies = dependencies
        self._holders = holders
        self._route = route
        self._artifacts = artifacts
        self._decisions = decisions
        self._questions = questions
        self._runner_requeues = runner_requeues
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
        self._node_defaults = node_defaults
        self._users = users
        self._audience = audience

    def load(self, chunk_id: str) -> ChunkDetailInputs | None:
        """The chunk's inputs, or ``None`` when no live chunk has ``chunk_id``."""
        with self._units.read() as transaction:
            read = self._read(chunk_id, transaction)
        if read is None:
            return None
        chunk = read.chunk
        sources = self._work_sources.bindings(pointer.source for pointer in chunk.work_refs)
        return ChunkDetailInputs(
            work_refs=tuple(pointer_views(chunk.work_refs, sources, read.holders)),
            names_runners=self._audience.names_runners,
            chunk=read.chunk,
            facts=read.facts,
            graph_summaries=read.graph_summaries,
            node_names=read.node_names,
            pending_graph=read.pending_graph,
            node_defaults=self._node_defaults.current(),
            blocked=read.blocked,
            blocked_elsewhere=read.blocked_elsewhere,
            neighborhood=read.neighborhood,
            delete_refusal=read.delete_refusal,
            route=read.route,
            runner_names=read.runner_names,
            decision=read.decision,
            resolutions=read.resolutions,
            runner_requeues=read.runner_requeues,
            questions=read.questions,
            artifacts=read.artifacts,
            project=read.project,
            urgencies=read.urgencies,
            delivery=read.delivery,
            captured=read.captured,
            repo_config=read.repo_config,
            submissions=read.submissions,
            flow_places=read.flow_places,
            flow_record=read.flow_record,
            people=usernames(self._users, _people_of(read)),
        )

    def _read(self, chunk_id: str, transaction: ReadTransaction) -> _DetailRead | None:
        """The chunk, each of its work refs' live holder, and every other part of its inputs — all read on
        ``transaction``."""
        chunk = self._records.get(chunk_id, transaction=transaction)
        if chunk is None:
            return None
        facts = self._facts.facts_of(chunk, transaction=transaction) or ChunkFacts(minted=True)
        edges = self._dependencies.standing_edges_for(chunk_id, transaction=transaction)
        holders, other_facts = self._holders.live_holders_with_facts(
            chunk.work_refs,
            known={chunk_id: facts},
            also=(_neighbor_of(chunk_id, edge) for edge in edges),
            transaction=transaction,
        )
        confined = self._audience.confined
        hidden = (
            confined.hidden.around(chunk_id, facts.status(), edges, transaction=transaction)
            if confined is not None
            else HiddenNeighbors()
        )
        blocked, neighborhood, refusal = dependency_views(chunk_id, edges, facts, other_facts, hidden)

        names = GraphNames(self._graphs, transaction=transaction)
        names.prime(_detail_graph_ids(chunk, facts))
        pending = facts.hub_node_pending()
        pending_graph = names.graph(chunk.graph_id) if pending is not None and facts.open_escalation() is None else None

        route = self._route.route_of(chunk_id, transaction=transaction)
        decision = self._decisions.decision_for_chunk(chunk_id, transaction=transaction)
        questions = self._questions.load_questions(chunk_id, transaction=transaction)
        runner_requeues = self._runner_requeues.runner_requeues_for_chunk(chunk_id, transaction=transaction)
        runner_ids = sorted(
            {
                runner_id
                for runner_id in (
                    route.runner_id if route is not None else None,
                    decision.imposed_by_runner_id if decision is not None else None,
                    *(question.runner_id for question in questions),
                    *(requeue.runner_id for requeue in runner_requeues),
                )
                if runner_id is not None
            }
        )
        runner_names = self._registry.names_for(runner_ids, transaction=transaction) if runner_ids else {}

        artifacts = self._artifacts.load_artifacts(chunk_id, transaction=transaction)
        sources = self._artifacts.delivery_sources_for([chunk_id], transaction=transaction)
        source = sources.get(chunk_id, DeliverySources())
        captured = self._chunk_targets.captured_for([chunk_id], transaction=transaction).get(chunk_id, {})
        config = self._repo_configs.resolve(
            [chunk.project_id],
            repositories=captured,
            with_forges=_needs_forges(artifacts, source),
            transaction=transaction,
        )
        declarations = delivery_declarations_for([chunk], sources, config=config, captured={chunk_id: captured})
        delivery = DeliveryRead.of(
            facts,
            source,
            declarations.get(chunk_id, []),
            self._commit_links.for_chunks([chunk], config)[chunk_id],
        )

        project = (
            self._projects.get(chunk.project_id, transaction=transaction) if chunk.project_id is not None else None
        )
        places = self._lines.chunk_places(
            [chunk_id],
            transaction=transaction,
            known=LineKnown(chunks={chunk_id: (chunk, facts)}, repositories=config.records),
        )
        return _DetailRead(
            holders=holders,
            chunk=chunk,
            facts=facts,
            graph_summaries=names.summaries(),
            node_names=names.node_names(),
            pending_graph=pending_graph,
            blocked=blocked,
            blocked_elsewhere=hidden.waits,
            neighborhood=neighborhood,
            delete_refusal=refusal,
            route=route,
            runner_names=runner_names,
            decision=decision,
            resolutions=tuple(self._decisions.resolutions_for_chunk(chunk_id, transaction=transaction)),
            runner_requeues=tuple(runner_requeues),
            questions=tuple(questions),
            artifacts=tuple(artifacts),
            project=project,
            urgencies=self._urgency_reading.by_id(transaction=transaction),
            delivery=delivery,
            captured=captured,
            repo_config=config,
            submissions=tuple(self._flows.submissions_of(chunk_id, transaction=transaction)) if facts.bounces else (),
            flow_places=tuple(places.get(chunk_id, [])),
            flow_record=tuple(self._flow_views.chunk_records([chunk_id], transaction=transaction).get(chunk_id, [])),
        )


def _people_of(read: _DetailRead) -> list[str | None]:
    """Every actor the detail renders: the open pause's, each restart's and requeue's, the gate's and each
    resolution's resolver, and each answerer."""
    pause = read.facts.open_pause()
    return [
        pause.set_by if pause is not None else None,
        *(r.restarted_by for r in read.facts.restart_history()),
        *(r.requeued_by for r in read.facts.requeues),
        read.decision.resolved_by if read.decision is not None else None,
        *(r.resolved_by for r in read.resolutions),
        *(q.answered_by for q in read.questions),
    ]


def _neighbor_of(chunk_id: str, edge: DependencyEdge) -> str:
    return edge.prerequisite_chunk_id if edge.dependent_chunk_id == chunk_id else edge.dependent_chunk_id


def _needs_forges(artifacts: Sequence[StoredArtifact], source: DeliverySources) -> bool:
    """Whether the detail renders a forge address: a git-commit artifact's branch link, or a delivery that declares
    or lands a repository."""
    return (
        any(isinstance(row.artifact, GitCommitArtifact) for row in artifacts)
        or bool(source.markers)
        or bool(source.legacy_landed)
    )


def _detail_graph_ids(chunk: Chunk, facts: ChunkFacts) -> set[str]:
    """Every graph id one chunk detail names: the current pin, every transition's, restart's and migration's own
    graph, and the intended migration's target — the full set the detail render's history walks against."""
    graph_ids = {chunk.graph_id}
    graph_ids.update(t.graph_id for t in facts.transitions if t.graph_id is not None)
    for r in facts.restarts:
        graph_ids.add(r.graph_id)
        if r.from_graph_id is not None:
            graph_ids.add(r.from_graph_id)
    for m in facts.migrations:
        graph_ids.add(m.from_graph_id)
        graph_ids.add(m.to_graph_id)
    if chunk.intended_migration is not None:
        graph_ids.add(chunk.intended_migration.graph_id)
    return graph_ids


def _neighbor_view(neighbor: ChunkNeighbor) -> ChunkNeighborView:
    return ChunkNeighborView(chunk_id=neighbor.chunk_id, status=neighbor.status, satisfied=neighbor.satisfied)


def dependency_views(
    chunk_id: str,
    edges: Sequence[DependencyEdge],
    facts: ChunkFacts,
    neighbor_facts: Mapping[str, ChunkFacts],
    hidden: HiddenNeighbors,
) -> tuple[BlockedView | None, ChunkNeighborhoodView, ChunkDeleteRefusal | None]:
    """The chunk's blocked marking, neighborhood and delete refusal, from its standing edges — its dependent edges
    among them — and its neighbors' facts. A ``hidden`` dependent refuses the delete as one shown does."""
    refusal = delete_refusal(facts, dependent_chunk_ids(chunk_id, edges))
    if refusal is None and hidden.depended_on:
        refusal = ChunkDeleteRefusal.DEPENDENTS
    if not edges:
        return None, ChunkNeighborhoodView(prerequisites=[], dependents=[]), refusal
    neighbor_ids = {_neighbor_of(chunk_id, edge) for edge in edges}
    statuses: dict[str, ChunkStatus] = {chunk_id: facts.status()}
    statuses.update(
        (neighbor_id, neighbor.status())
        for neighbor_id, neighbor in neighbor_facts.items()
        if neighbor_id in neighbor_ids
    )
    dependent_edges = [e for e in edges if e.dependent_chunk_id == chunk_id]
    blocked = blocked_view(derive_blocked_prerequisites(dependent_edges, statuses).get(chunk_id))
    neighborhood = derive_chunk_neighborhood(chunk_id, edges, statuses)
    return (
        blocked,
        ChunkNeighborhoodView(
            prerequisites=[_neighbor_view(n) for n in neighborhood.prerequisites],
            dependents=[_neighbor_view(n) for n in neighborhood.dependents],
        ),
        refusal,
    )


def render_chunk_detail(inputs: ChunkDetailInputs) -> ChunkDetail:
    """The chunk's detail aggregate, from its inputs alone, naming where it runs only to a reader told of runners."""
    detail = _render(inputs)
    return detail if inputs.names_runners else detail_without_runner(detail)


def _render(inputs: ChunkDetailInputs) -> ChunkDetail:
    chunk, facts = inputs.chunk, inputs.facts
    names = ResolvedGraphNames(inputs.graph_summaries, inputs.node_names)
    node_id, node_name = current_node(chunk, facts, names)
    graph_created_at = names.created_at(chunk.graph_id)
    people = inputs.people
    history = ChunkHistoryView(facts, names, people)
    status = facts.status()
    runner_names = inputs.runner_names
    project = project_label_fields(chunk.project_id, inputs.project)
    decision = inputs.decision
    return ChunkDetail(
        chunk_id=chunk.chunk_id,
        environments_wanted=chunk.environments_wanted,
        graph_id=chunk.graph_id,
        graph_name=names.graph_name(chunk.graph_id),
        graph_created_at=iso_utc(graph_created_at) if graph_created_at is not None else None,
        status=status,
        current_node_id=node_id,
        current_node_name=node_name,
        pausable=verb_legal_from(ChunkVerb.PAUSE, status),
        status_if_paused=facts.status_if_paused(),
        completable=not is_completion_replay(facts),
        stopped_at=iso_utc(facts.stopped_at) if facts.stopped_at is not None else None,
        operator_completed_at=iso_utc(facts.operator_completed_at) if facts.operator_completed_at is not None else None,
        deletable=verb_legal_from(ChunkVerb.DELETE, status),
        delete_refusal=inputs.delete_refusal,
        promotable=is_promotable(facts),
        graph_editable=is_graph_editable(facts),
        terminal=status in TERMINAL_STATUSES,
        current_node_terminal=node_id == RESERVED_TERMINAL,
        latest_epoch=facts.latest_epoch(),
        work_refs=list(inputs.work_refs),
        default_model=list(chunk.default_model),
        default_effort=chunk.default_effort,
        default_harnesses=list(chunk.default_harnesses),
        intended_migration=intended_migration_view(chunk, names),
        urgency=urgency_ref(chunk.urgency_id, inputs.urgencies),
        route=_route_view(inputs.route, runner_names),
        escalation=_escalation_view(facts),
        pause=pause_view(facts.open_pause(), people),
        blocked=inputs.blocked,
        blocked_elsewhere=inputs.blocked_elsewhere,
        neighborhood=inputs.neighborhood,
        decision=to_decision_view(decision, runner_names, people, project) if decision is not None else None,
        history=history.transitions(),
        migrations=history.migrations(),
        restarts=history.restarts(),
        resolutions=[_resolution_view(resolution, people) for resolution in inputs.resolutions],
        requeues=history.requeues(),
        runner_requeues=[
            RunnerRequeueView(
                requeued_at=iso_utc(requeue.requeued_at),
                runner_name=runner_names.get(requeue.runner_id),
                note=requeue.note,
            )
            for requeue in inputs.runner_requeues
        ],
        artifacts=_artifact_views(inputs),
        questions=[
            question_view(
                question, runner_names, people, project, superseded_by_restart=facts.restarted_past(question.epoch)
            )
            for question in inputs.questions
        ],
        **delivery_fields(inputs.delivery),
        repository_targets=repository_target_views(chunk, inputs.captured, inputs.repo_config),
        cost=usage_total_view(facts.usage_total()),
        usage=_usage_views(facts),
        pending=_pending_view(facts, inputs.pending_graph, inputs.node_defaults),
        bounces=bounce_views(facts, inputs.submissions),
        flow_places=list(inputs.flow_places),
        # The whole flow history, not its newest fact: the board derives its wait and landing summaries from it.
        flow_record=[fact_view(fact) for fact in inputs.flow_record],
        **project,
    )


def _route_view(route: Route | None, runner_names: Mapping[str, str]) -> RouteView | None:
    if route is None:
        return None
    return RouteView(
        runner_id=route.runner_id,
        runner_name=runner_names.get(route.runner_id),
        workspace_id=route.workspace_id,
        environment_ids=route.environment_ids,
    )


def _resolution_view(resolution: GateResolution, people: Usernames) -> ResolutionView:
    return ResolutionView(
        decision_id=resolution.decision_id,
        node_id=resolution.node_id,
        node_name=resolution.node_name,
        epoch=resolution.epoch,
        choice=resolution.choice,
        resolved_by=username_of(people, resolution.resolved_by),
        resolved_at=iso_utc(resolution.resolved_at),
        overrode_red_checks=resolution.overrode_red_checks,
        note=resolution.note,
    )


def _escalation_view(facts: ChunkFacts) -> ChunkEscalationView | None:
    escalation = facts.open_escalation()
    if escalation is None:
        return None
    return ChunkEscalationView(
        epoch=escalation.epoch,
        takeover_command=escalation.takeover_command,
        wrapped_takeover_command=escalation.wrapped_takeover_command,
        cause=escalation.cause,
        detail=escalation.detail,
    )


def _pending_view(facts: ChunkFacts, graph: Graph | None, defaults: HubNodeDefaults) -> PendingView | None:
    """The pending hub node's poll, named in the chunk's pinned graph — whose node carries the poll policy, its
    unauthored values the hub's ``defaults``."""
    pending = facts.hub_node_pending()
    if pending is None or facts.open_escalation() is not None:
        return None
    node = graph.node_by_id(pending.node_id) if graph is not None else None
    if node is None:
        return None
    return PendingView(
        node_name=node.name,
        next_poll_at=iso_utc(PollPolicy.of(node, defaults).due_at(pending)),
        kind=open_value(WaitKind, pending.kind),
        since=iso_utc(facts.hub_node_pending_since(node_id=pending.node_id, epoch=pending.epoch) or pending.polled_at),
    )


def _usage_views(facts: ChunkFacts) -> list[ChunkUsageView]:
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
        for u in sorted(facts.usage, key=lambda u: u.recorded_at)
    ]


def _artifact_views(inputs: ChunkDetailInputs) -> list[ArtifactView]:
    """The chunk's inline artifact store — every entry, with an asset's content and a git-commit's pinned reference
    surfaced; ordered by ``{node}.{name}.{epoch}`` so a re-run's later-epoch entry follows its predecessors
    (append-only history)."""
    rows = inputs.artifacts
    branch_link = (
        branch_links(inputs.chunk, inputs.repo_config)
        if any(isinstance(row.artifact, GitCommitArtifact) for row in rows)
        else no_branch_link
    )
    views: list[ArtifactView] = []
    for row in sorted(rows, key=lambda r: (r.node_name, r.name, r.epoch)):
        artifact = row.artifact
        artifact_id = Id.parse(row.artifact_id)
        attached = artifact_id.minted_at if artifact_id is not None else None
        recorded_at = iso_utc(attached) if attached is not None else None
        produced_at = iso_utc(row.produced_at) if row.produced_at is not None else None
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
                    produced_at=produced_at,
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
                    produced_at=produced_at,
                    content=artifact.content,
                )
            )
    return views
