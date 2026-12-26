"""Opens a request's narrowed reads (``src/winter_fleet/hub/scopes/narrowed.py``): adapters of the request's own, each
over its tenant's connections confined to the projects the request may read, never the tenant's shared ones."""

from __future__ import annotations

from winter_fleet.foundation.clock import IClock
from winter_fleet.hub.auth.users import IReadUserRepository
from winter_fleet.hub.domain.cadence.services import CadenceAttention, CadenceReading
from winter_fleet.hub.domain.chunk.dependencies import HiddenDependencies
from winter_fleet.hub.domain.chunk.live_reads import LiveHolderReads
from winter_fleet.hub.domain.chunk.ports.commit_links import ILandedCommitLinks
from winter_fleet.hub.domain.delivery.lines import FlowLineFactory
from winter_fleet.hub.domain.delivery.node_defaults import LiveNodeDefaults
from winter_fleet.hub.domain.garden.findings.trend import GardenTrendService
from winter_fleet.hub.domain.garden.formats import IGardenFormats
from winter_fleet.hub.domain.garden.runs.baselines import RoutineBaselineService
from winter_fleet.hub.domain.garden.runs.history import GardenRunService
from winter_fleet.hub.domain.garden.runs.sweeps import GardenSweepsService
from winter_fleet.hub.domain.operations.queue import QueueOrder
from winter_fleet.hub.domain.projects.repo_config import ProjectRepoConfigs
from winter_fleet.hub.domain.projects.targets import ChunkTargets
from winter_fleet.hub.domain.urgency.services import UrgencyReading
from winter_fleet.hub.scopes.narrowed import (
    NarrowedCheckReads,
    NarrowedChunkPorts,
    NarrowedChunkReads,
    NarrowedCredentialReads,
    NarrowedDeliveryReads,
    NarrowedForgeReads,
    NarrowedGraphReads,
    NarrowedHolderReads,
    NarrowedLinkReads,
    NarrowedMarkIcons,
    NarrowedProjectReads,
    NarrowedReads,
    NarrowedReadUnits,
    NarrowedRepositoryReads,
    NarrowedRunnerNames,
    NarrowedUrgencyReads,
    NarrowedWorkContents,
    NarrowedWorkItemReads,
    NarrowedWorkSourceReads,
    TenantLine,
)
from winter_fleet.hub.scopes.narrowed_garden import (
    NarrowedCadenceReads,
    NarrowedFindingReads,
    NarrowedProposalReads,
    NarrowedRoutineReads,
    NarrowedRunReads,
    NarrowedScopeReads,
)
from winter_fleet.hub.store.errors import HubStoreConnections
from winter_fleet.hub.store.internal.cadence_store import CadenceStore
from winter_fleet.hub.store.internal.check_definitions import CheckDefinitionStore
from winter_fleet.hub.store.internal.chunk_artifacts_store import ChunkArtifactsStore
from winter_fleet.hub.store.internal.chunk_decisions_store import ChunkDecisionsStore
from winter_fleet.hub.store.internal.chunk_delivery_store import ChunkDeliveryStore
from winter_fleet.hub.store.internal.chunk_dependencies_store import ChunkDependenciesStore
from winter_fleet.hub.store.internal.chunk_facts_store import ChunkFactsStore
from winter_fleet.hub.store.internal.chunk_questions_store import ChunkQuestionsStore
from winter_fleet.hub.store.internal.chunk_queue_store import ChunkQueueStore
from winter_fleet.hub.store.internal.chunk_record_store import ChunkRecordStore
from winter_fleet.hub.store.internal.chunk_route_store import ChunkRouteStore
from winter_fleet.hub.store.internal.chunk_runner_requeues_store import ChunkRunnerRequeuesStore
from winter_fleet.hub.store.internal.chunk_targets_store import ChunkTargetsStore
from winter_fleet.hub.store.internal.chunk_work_refs_store import ChunkWorkRefsStore
from winter_fleet.hub.store.internal.credential_record_store import CredentialRecordStore
from winter_fleet.hub.store.internal.errand_runs_store import ErrandRunsStore
from winter_fleet.hub.store.internal.finding_store import FindingSetStore, FindingStore
from winter_fleet.hub.store.internal.flow_store import FlowStore
from winter_fleet.hub.store.internal.forge_record_store import ForgeRecordStore
from winter_fleet.hub.store.internal.garden_proposal_closure_store import GardenProposalClosureStore
from winter_fleet.hub.store.internal.garden_proposal_store import GardenProposalStore
from winter_fleet.hub.store.internal.garden_run_store import GardenRunStore
from winter_fleet.hub.store.internal.garden_sweeps_store import GardenSweepsStore
from winter_fleet.hub.store.internal.garden_trend_store import GardenTrendStore
from winter_fleet.hub.store.internal.graph_store import GraphStore
from winter_fleet.hub.store.internal.mark_icon_store import MarkIconStore
from winter_fleet.hub.store.internal.project_link_store import ProjectLinkStore
from winter_fleet.hub.store.internal.project_store import ProjectStore
from winter_fleet.hub.store.internal.repository_record_store import RepositoryRecordStore
from winter_fleet.hub.store.internal.routine_scope_store import RoutineScopeStore
from winter_fleet.hub.store.internal.routine_store import RoutineStore
from winter_fleet.hub.store.internal.runner_registry_store import RunnerRegistryStore
from winter_fleet.hub.store.internal.scope_store import ScopeStore
from winter_fleet.hub.store.internal.tenant_settings_store import TenantSettingsStore
from winter_fleet.hub.store.internal.urgency_chunks_store import UrgencyChunksStore
from winter_fleet.hub.store.internal.urgency_store import UrgencyOrderStore, UrgencyStore
from winter_fleet.hub.store.internal.work_item_store import WorkItemStore
from winter_fleet.hub.store.internal.work_source_record_store import WorkSourceRecordStore
from winter_fleet.hub.store.scoped import ScopedConnections
from winter_fleet.hub.store.transactions import HubReadUnits, SharedReadUnits
from winter_fleet.hub.tenancy import AllProjects, StoreScope
from winter_fleet.hub.work_sources.hub_items import HubItemSource
from winter_fleet.hub.work_sources.source import IWorkSourceRegistry


class NarrowedReadsOpener:
    """Opens narrowed reads over one tenant's connections. ``users`` are the hub's people, no project's; ``sources``
    ask a configured source for the items a visible chunk points at; ``commit_links`` and ``node_defaults`` read no
    project's rows; ``formats`` parse what a run delivered."""

    def __init__(
        self,
        connections: HubStoreConnections,
        tenant: StoreScope,
        clock: IClock,
        users: IReadUserRepository,
        sources: IWorkSourceRegistry,
        commit_links: ILandedCommitLinks,
        node_defaults: LiveNodeDefaults,
        formats: IGardenFormats,
    ) -> None:
        self._connections = connections
        self._tenant = tenant
        self._clock = clock
        self._users = users
        self._sources = sources
        self._commit_links = commit_links
        self._node_defaults = node_defaults
        self._formats = formats

    def open(self, projects: AllProjects | frozenset[str], *, tenant_view: bool) -> NarrowedReads:
        scope = StoreScope(self._tenant.tenant, projects)
        store = self._connections.scoped(scope)
        tenants = None if isinstance(projects, AllProjects) else self._connections.scoped(self._tenant)
        graphs = GraphStore(store)
        findings = FindingStore(store)
        routines, scopes, routine_scopes = RoutineStore(store), ScopeStore(store), RoutineScopeStore(store)
        items = WorkItemStore(store)
        holders = LiveHolderReads(
            work_refs=ChunkWorkRefsStore(store, self._clock), facts=ChunkFactsStore(store, self._clock)
        )
        urgencies = UrgencyReading(
            urgencies=UrgencyStore(store),
            order=UrgencyOrderStore(store),
            settings=TenantSettingsStore(store),
            chunks=UrgencyChunksStore(store),
        )
        return NarrowedReads(
            scope=scope,
            tenant_view=tenant_view,
            units=NarrowedReadUnits(HubReadUnits(store)),
            chunks=NarrowedChunkReads(ChunkRecordStore(store, self._clock)),
            projects=NarrowedProjectReads(ProjectStore(store), None if tenants is None else ProjectStore(tenants)),
            links=NarrowedLinkReads(ProjectLinkStore(store)),
            checks=NarrowedCheckReads(CheckDefinitionStore(store)),
            repositories=NarrowedRepositoryReads(
                RepositoryRecordStore(store), None if tenants is None else RepositoryRecordStore(tenants)
            ),
            work_sources=NarrowedWorkSourceReads(
                WorkSourceRecordStore(store), None if tenants is None else WorkSourceRecordStore(tenants)
            ),
            forges=NarrowedForgeReads(ForgeRecordStore(store)),
            credentials=NarrowedCredentialReads(CredentialRecordStore(store)),
            runners=NarrowedRunnerNames(RunnerRegistryStore(store)),
            urgencies=NarrowedUrgencyReads(urgencies),
            graphs=NarrowedGraphReads(graphs, graphs, graphs),
            icons=NarrowedMarkIcons(MarkIconStore(store)),
            work_items=NarrowedWorkItemReads(items),
            holders=NarrowedHolderReads(holders),
            contents=NarrowedWorkContents(HubItemSource(items, self._users), self._sources, tenant_view=tenant_view),
            delivery=NarrowedDeliveryReads(ChunkDeliveryStore(store), numbered=scope.narrowed),
            chunk_views=self._chunk_ports(store, holders, urgencies),
            findings=NarrowedFindingReads(findings, whole=tenants is None),
            proposals=NarrowedProposalReads(GardenProposalStore(store), GardenProposalClosureStore(store)),
            scopes=NarrowedScopeReads(scopes, routine_scopes),
            routines=NarrowedRoutineReads(
                routines,
                routine_scopes,
                baselines=RoutineBaselineService(
                    finding_sets=FindingSetStore(store), delivery=ChunkDeliveryStore(store)
                ),
                sweeps=GardenSweepsService(repo=GardenSweepsStore(store), scopes=scopes, routine_scopes=routine_scopes),
                trends=GardenTrendService(repo=GardenTrendStore(store)),
            ),
            cadences=self._cadences(store, routines, scopes, routine_scopes, graphs),
            runs=NarrowedRunReads(
                GardenRunService(
                    repo=GardenRunStore(store),
                    chunk_records=ChunkRecordStore(store, self._clock),
                    chunk_facts=ChunkFactsStore(store, self._clock),
                    findings=findings,
                    formats=self._formats,
                    clock=self._clock,
                ),
                tenant_view=tenant_view,
            ),
        )

    def _chunk_ports(
        self, store: ScopedConnections, holders: LiveHolderReads, urgencies: UrgencyReading
    ) -> NarrowedChunkPorts:
        clock = self._clock
        tenant = self._connections.scoped(self._tenant)
        records, repositories, links = (
            ChunkRecordStore(store, clock),
            RepositoryRecordStore(store),
            ProjectLinkStore(store),
        )
        graphs, flows, tenant_flows = GraphStore(store), FlowStore(store, clock), FlowStore(tenant, clock)
        tenant_facts = ChunkFactsStore(tenant, clock)
        return NarrowedChunkPorts(
            units=SharedReadUnits(store, tenant) if store.scope.narrowed else HubReadUnits(store),
            records=records,
            facts=ChunkFactsStore(store, clock),
            dependencies=ChunkDependenciesStore(store, clock),
            route=ChunkRouteStore(store, clock),
            holders=holders,
            artifacts=ChunkArtifactsStore(store, clock),
            decisions=ChunkDecisionsStore(store, clock),
            questions=ChunkQuestionsStore(store, clock),
            runner_requeues=ChunkRunnerRequeuesStore(store),
            order=QueueOrder(
                queue=ChunkQueueStore(store, clock), record=records, urgency_order=UrgencyOrderStore(store)
            ),
            graphs=graphs,
            urgencies=urgencies,
            projects=ProjectStore(store),
            repositories=repositories,
            # The forges give a visible repository's web addresses, which name no forge.
            repo_configs=ProjectRepoConfigs(links=links, records=repositories, forges=ForgeRecordStore(tenant)),
            targets=ChunkTargets(targets=ChunkTargetsStore(store), links=links, records=repositories),
            commit_links=self._commit_links,
            runners=RunnerRegistryStore(store),
            work_sources=self._sources,
            flows=flows,
            flow_views=flows,
            node_defaults=self._node_defaults,
            line=TenantLine(
                flows=tenant_flows,
                flow_views=tenant_flows,
                lines=FlowLineFactory(
                    facts=tenant_facts,
                    record=ChunkRecordStore(tenant, clock),
                    graphs=GraphStore(tenant),
                    node_defaults=self._node_defaults,
                ),
            ),
            hidden=HiddenDependencies(dependencies=ChunkDependenciesStore(tenant, clock), facts=tenant_facts)
            if store.scope.narrowed
            else None,
        )

    def _cadences(
        self,
        store: ScopedConnections,
        routines: RoutineStore,
        scopes: ScopeStore,
        routine_scopes: RoutineScopeStore,
        graphs: GraphStore,
    ) -> NarrowedCadenceReads:
        cadences = CadenceStore(store)
        attention = CadenceAttention(routines=routines, routine_scopes=routine_scopes, scopes=scopes, graphs=graphs)
        return NarrowedCadenceReads(
            cadences,
            CadenceReading(cadences=cadences, attention=attention, runs=ErrandRunsStore(store), clock=self._clock),
        )
