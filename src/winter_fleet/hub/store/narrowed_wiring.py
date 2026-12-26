"""Opens a request's narrowed reads (``src/winter_fleet/hub/scopes/narrowed.py``): adapters of the request's own, each
over its tenant's connections confined to the projects the request may read, never the tenant's shared ones."""

from __future__ import annotations

from winter_fleet.foundation.clock import IClock
from winter_fleet.hub.auth.users import IReadUserRepository
from winter_fleet.hub.domain.cadence.services import CadenceAttention, CadenceReading
from winter_fleet.hub.domain.chunk.live_reads import LiveHolderReads, OpenEscalationReads
from winter_fleet.hub.domain.garden.findings.trend import GardenTrendService
from winter_fleet.hub.domain.garden.formats import IGardenFormats
from winter_fleet.hub.domain.garden.runs.baselines import RoutineBaselineService
from winter_fleet.hub.domain.garden.runs.history import GardenRunService
from winter_fleet.hub.domain.garden.runs.sweeps import GardenSweepsService
from winter_fleet.hub.domain.urgency.services import UrgencyReading
from winter_fleet.hub.scopes.narrowed import (
    NarrowedCheckReads,
    NarrowedChunkReads,
    NarrowedCredentialReads,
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
    NarrowedSecretReads,
    NarrowedUrgencyReads,
    NarrowedWorkContents,
    NarrowedWorkItemReads,
    NarrowedWorkSourceReads,
)
from winter_fleet.hub.scopes.narrowed_garden import (
    NarrowedCadenceReads,
    NarrowedFindingReads,
    NarrowedProposalReads,
    NarrowedRoutineReads,
    NarrowedRunReads,
    NarrowedScopeReads,
)
from winter_fleet.hub.scopes.narrowed_history import (
    NarrowedChangeReads,
    NarrowedEventQueries,
    NarrowedFeedReads,
    NarrowedOperationalReads,
    NarrowedTranscriptReads,
    NarrowedUsageReads,
)
from winter_fleet.hub.store.errors import HubStoreConnections
from winter_fleet.hub.store.internal.analytics_event_query_store import AnalyticsEventQueryStore
from winter_fleet.hub.store.internal.analytics_operational_store import AnalyticsOperationalStore
from winter_fleet.hub.store.internal.cadence_store import CadenceStore
from winter_fleet.hub.store.internal.check_definitions import CheckDefinitionStore
from winter_fleet.hub.store.internal.chunk_delivery_store import ChunkDeliveryStore
from winter_fleet.hub.store.internal.chunk_escalations_store import ChunkEscalationsStore
from winter_fleet.hub.store.internal.chunk_events_store import ChunkEventsStore
from winter_fleet.hub.store.internal.chunk_facts_store import ChunkFactsStore
from winter_fleet.hub.store.internal.chunk_record_store import ChunkRecordStore
from winter_fleet.hub.store.internal.chunk_usage_store import ChunkUsageStore
from winter_fleet.hub.store.internal.chunk_work_refs_store import ChunkWorkRefsStore
from winter_fleet.hub.store.internal.config_change_store import ConfigChangeStore
from winter_fleet.hub.store.internal.credential_record_store import CredentialRecordStore
from winter_fleet.hub.store.internal.errand_runs_store import ErrandRunsStore
from winter_fleet.hub.store.internal.finding_store import FindingSetStore, FindingStore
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
from winter_fleet.hub.store.internal.secret_store import SecretStore
from winter_fleet.hub.store.internal.tenant_settings_store import TenantSettingsStore
from winter_fleet.hub.store.internal.transcript_segment_store import TranscriptSegmentStore
from winter_fleet.hub.store.internal.urgency_chunks_store import UrgencyChunksStore
from winter_fleet.hub.store.internal.urgency_store import UrgencyOrderStore, UrgencyStore
from winter_fleet.hub.store.internal.work_item_store import WorkItemStore
from winter_fleet.hub.store.internal.work_source_record_store import WorkSourceRecordStore
from winter_fleet.hub.store.scoped import ScopedConnections
from winter_fleet.hub.store.transactions import HubReadUnits
from winter_fleet.hub.tenancy import AllProjects, StoreScope
from winter_fleet.hub.work_sources.hub_items import HubItemSource
from winter_fleet.hub.work_sources.source import IWorkSourceRegistry


class NarrowedReadsOpener:
    """Opens narrowed reads over one tenant's connections. ``users`` are the hub's people, no project's; ``sources``
    ask a configured source for the items a visible chunk points at; ``formats`` parse what a run delivered."""

    def __init__(
        self,
        connections: HubStoreConnections,
        tenant: StoreScope,
        clock: IClock,
        users: IReadUserRepository,
        sources: IWorkSourceRegistry,
        formats: IGardenFormats,
    ) -> None:
        self._connections = connections
        self._tenant = tenant
        self._clock = clock
        self._users = users
        self._sources = sources
        self._formats = formats

    def open(self, projects: AllProjects | frozenset[str], *, tenant_view: bool) -> NarrowedReads:
        scope = StoreScope(self._tenant.tenant, projects)
        store = self._connections.scoped(scope)
        tenants = None if isinstance(projects, AllProjects) else self._connections.scoped(self._tenant)
        graphs = GraphStore(store)
        findings = FindingStore(store)
        routines, scopes, routine_scopes = RoutineStore(store), ScopeStore(store), RoutineScopeStore(store)
        items, runners = WorkItemStore(store), RunnerRegistryStore(store)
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
            secrets=NarrowedSecretReads(SecretStore(store)),
            runners=NarrowedRunnerNames(runners),
            urgencies=NarrowedUrgencyReads(urgencies),
            graphs=NarrowedGraphReads(graphs, graphs, graphs),
            icons=NarrowedMarkIcons(MarkIconStore(store)),
            work_items=NarrowedWorkItemReads(items),
            holders=NarrowedHolderReads(holders),
            contents=NarrowedWorkContents(HubItemSource(items, self._users), self._sources, tenant_view=tenant_view),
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
            feeds=NarrowedFeedReads(
                ChunkEventsStore(store, self._clock),
                OpenEscalationReads(
                    escalations=ChunkEscalationsStore(store, self._clock), facts=ChunkFactsStore(store, self._clock)
                ),
                runners,
                tenant_view=tenant_view,
            ),
            changes=NarrowedChangeReads(ConfigChangeStore(store)),
            usage=NarrowedUsageReads(ChunkUsageStore(store, self._clock)),
            events=NarrowedEventQueries(AnalyticsEventQueryStore(store)),
            operational=NarrowedOperationalReads(AnalyticsOperationalStore(store)),
            transcripts=NarrowedTranscriptReads(TranscriptSegmentStore(store)),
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
