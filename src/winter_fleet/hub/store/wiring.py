"""The hub store's adapter registrations: every adapter and transaction primitive ``hub/store`` defines, handed back as
the ``Ref`` an area aliases its ports onto — the transaction primitives aliased onto ``IHubTransactions`` and
``IHubReadUnits`` here. The tenant-scoped adapters are registered over the tenant's one :class:`ScopedConnections`. The
store-free graph declares each registered key absent, from the same roster.

The only module besides the composition roots naming ``hub/store/internal``; it acquires nothing.
The process registrations (``register_process``, ``register_tenancy``), the exports and the invariant checker are
process-scoped, not over a tenant's connections."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, cast

from sqlalchemy import Engine

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.registry.interface import Lifetime, Ref, Registry, port
from winter_fleet.foundation.roles import adapter_model
from winter_fleet.foundation.store import factories as store_factories
from winter_fleet.foundation.store.migrations import MigrationRunner
from winter_fleet.foundation.store.readiness import ReadinessService
from winter_fleet.foundation.store.status import IStoreStatusReader
from winter_fleet.hub.auth.credential_reads import MachineCredentialReads
from winter_fleet.hub.auth.invitations import IInvitationTokenReads, InvitationWriters
from winter_fleet.hub.config import HubConfig
from winter_fleet.hub.domain.cadence.ports import IReadCadenceCorpus
from winter_fleet.hub.domain.chunk.ports.work_refs import IReadWorkRefsCorpus
from winter_fleet.hub.domain.delivery.ports.flows import IReadFlowLinesCorpus
from winter_fleet.hub.domain.kernel.transactions import IHubReadUnits, IHubTransactions
from winter_fleet.hub.domain.observability.analytics.derivation import IReadDerivationCorpus
from winter_fleet.hub.domain.observability.egress.repository import IReadEgressEvents, IReadUsageCorpus
from winter_fleet.hub.domain.observability.tracing.repository import StepHydrations
from winter_fleet.hub.domain.work_items.closure import IReadCloseIntentCorpus
from winter_fleet.hub.open_tenants import IReadOpenTenants, OpenTenants
from winter_fleet.hub.scopes.narrowed import INarrowedReadsOpener
from winter_fleet.hub.store import MIGRATIONS_DIR
from winter_fleet.hub.store.errors import HubStoreConnections
from winter_fleet.hub.store.internal.act_store import ActStore
from winter_fleet.hub.store.internal.analytics_event_query_store import AnalyticsEventQueryStore
from winter_fleet.hub.store.internal.analytics_operational_store import AnalyticsOperationalStore
from winter_fleet.hub.store.internal.cadence_store import CadenceStore
from winter_fleet.hub.store.internal.check_definitions import CheckDefinitionStore
from winter_fleet.hub.store.internal.chunk_artifacts_store import ChunkArtifactsStore
from winter_fleet.hub.store.internal.chunk_decisions_store import ChunkDecisionsStore
from winter_fleet.hub.store.internal.chunk_delivery_store import ChunkDeliveryStore
from winter_fleet.hub.store.internal.chunk_dependencies_store import ChunkDependenciesStore
from winter_fleet.hub.store.internal.chunk_escalations_store import ChunkEscalationsStore
from winter_fleet.hub.store.internal.chunk_events_store import ChunkEventsStore
from winter_fleet.hub.store.internal.chunk_facts_store import ChunkFactsStore
from winter_fleet.hub.store.internal.chunk_hub_exec_store import ChunkHubExecStore
from winter_fleet.hub.store.internal.chunk_lifecycle_store import ChunkLifecycleStore
from winter_fleet.hub.store.internal.chunk_movement_store import ChunkMovementStore
from winter_fleet.hub.store.internal.chunk_questions_store import ChunkQuestionsStore
from winter_fleet.hub.store.internal.chunk_queue_store import ChunkQueueStore
from winter_fleet.hub.store.internal.chunk_record_store import ChunkRecordStore
from winter_fleet.hub.store.internal.chunk_route_store import ChunkRouteStore
from winter_fleet.hub.store.internal.chunk_runner_requeues_store import ChunkRunnerRequeuesStore
from winter_fleet.hub.store.internal.chunk_targets_store import ChunkTargetsStore
from winter_fleet.hub.store.internal.chunk_usage_store import ChunkUsageStore
from winter_fleet.hub.store.internal.chunk_work_refs_store import ChunkWorkRefsStore
from winter_fleet.hub.store.internal.config_apply_store import ConfigApplyStore
from winter_fleet.hub.store.internal.config_change_store import ConfigChangeStore
from winter_fleet.hub.store.internal.config_import_store import ConfigImportStore
from winter_fleet.hub.store.internal.config_revisions_store import ConfigRevisionsStore
from winter_fleet.hub.store.internal.credential_record_store import CredentialRecordStore
from winter_fleet.hub.store.internal.credential_referrers import CredentialReferrersStore
from winter_fleet.hub.store.internal.egress_store import EgressStore
from winter_fleet.hub.store.internal.env_timeline_store import EnvTimelineStore
from winter_fleet.hub.store.internal.errand_runs_store import ErrandRunsStore
from winter_fleet.hub.store.internal.finding_store import FindingSetStore, FindingStore
from winter_fleet.hub.store.internal.flow_store import FlowStore, tenant_flows
from winter_fleet.hub.store.internal.forge_annotation_store import ForgeAnnotationStore
from winter_fleet.hub.store.internal.forge_record_store import ForgeRecordStore
from winter_fleet.hub.store.internal.forge_referrers import ForgeReferrersStore
from winter_fleet.hub.store.internal.garden_delivery_store import GardenDeliveryStore
from winter_fleet.hub.store.internal.garden_proposal_closure_store import GardenProposalClosureStore
from winter_fleet.hub.store.internal.garden_proposal_store import GardenProposalStore
from winter_fleet.hub.store.internal.garden_run_store import GardenRunStore
from winter_fleet.hub.store.internal.garden_sweeps_store import GardenSweepsStore
from winter_fleet.hub.store.internal.garden_trend_store import GardenTrendStore
from winter_fleet.hub.store.internal.graph_store import GraphStore
from winter_fleet.hub.store.internal.host_registry_store import HostRegistryStore
from winter_fleet.hub.store.internal.hub_event_log_store import HubEventLogStore
from winter_fleet.hub.store.internal.hub_scoped_reads import HubScopedReads, build_hub_scoped_reads
from winter_fleet.hub.store.internal.invariants import HubInvariants, TenantReads
from winter_fleet.hub.store.internal.invitation_store import InvitationStore
from winter_fleet.hub.store.internal.mark_icon_store import MarkIconStore
from winter_fleet.hub.store.internal.project_link_store import ProjectLinkStore
from winter_fleet.hub.store.internal.project_position_store import ProjectPositionStore
from winter_fleet.hub.store.internal.project_store import ProjectStore
from winter_fleet.hub.store.internal.repository_record_store import RepositoryRecordStore
from winter_fleet.hub.store.internal.review_findings_store import ReviewFindingsStore
from winter_fleet.hub.store.internal.routine_scope_store import RoutineScopeStore
from winter_fleet.hub.store.internal.routine_store import RoutineStore
from winter_fleet.hub.store.internal.run_context_store import RunContextStore
from winter_fleet.hub.store.internal.runner_registry_store import RunnerRegistryStore
from winter_fleet.hub.store.internal.scope_store import ScopeStore
from winter_fleet.hub.store.internal.secret_referrers import SecretReferrersStore
from winter_fleet.hub.store.internal.secret_store import SecretStore
from winter_fleet.hub.store.internal.tenant_admin_store import TenantAdministrationStore
from winter_fleet.hub.store.internal.tenant_settings_store import TenantSettingsStore
from winter_fleet.hub.store.internal.tenant_teardown_store import TenantTeardownStore
from winter_fleet.hub.store.internal.trace_store import ProjectLabels, TraceStore
from winter_fleet.hub.store.internal.transcript_event_store import TranscriptEventStore
from winter_fleet.hub.store.internal.transcript_segment_store import TranscriptSegmentStore
from winter_fleet.hub.store.internal.urgency_chunks_store import UrgencyChunksStore
from winter_fleet.hub.store.internal.urgency_store import UrgencyOrderStore, UrgencyStore
from winter_fleet.hub.store.internal.work_item_store import WorkItemStore
from winter_fleet.hub.store.internal.work_source_record_store import WorkSourceRecordStore
from winter_fleet.hub.store.narrowed_wiring import NarrowedReadsOpener
from winter_fleet.hub.store.scoped import ScopedConnections
from winter_fleet.hub.store.transactions import ClosedTenantUnits, HubReadUnits, HubTransactions
from winter_fleet.hub.tenancy import STORE_UNAVAILABLE, StoreScope


class StoreRefs:
    """The ``Ref`` of each adapter a registration handed back, by its class — what an area aliases its own ports
    onto."""

    def __init__(self, refs: Mapping[type[Any], Ref[Any]]) -> None:
        self._refs = dict(refs)

    def of[T](self, adapter: type[T]) -> Ref[T]:
        """The ``Ref`` of ``adapter``'s one registration."""
        return self._refs[adapter]


#: The tenant's connection-bound services: its transaction primitives and its invitation store.
_TENANT_SERVICES: tuple[type[Any], ...] = (
    HubTransactions,
    HubReadUnits,
    InvitationStore,
)

#: The garden authoring adapters, whose ``Ref`` the garden area aliases its ports onto.
_GARDEN_AUTHORING_SERVICES: tuple[type[Any], ...] = (
    ScopeStore,
    RoutineStore,
    RoutineScopeStore,
    GardenProposalStore,
    GardenProposalClosureStore,
    FindingSetStore,
    RunContextStore,
)

#: The garden materialization adapters, whose ``Ref`` the garden area aliases its delivery ports onto.
_GARDEN_MATERIALIZATION_SERVICES: tuple[type[Any], ...] = (GardenDeliveryStore, ReviewFindingsStore)
#: The garden run-read adapters, whose ``Ref`` the garden area aliases its ports onto.
_GARDEN_RUNS_SERVICES: tuple[type[Any], ...] = (
    GardenTrendStore,
    GardenSweepsStore,
    GardenRunStore,
)

#: The configured-record adapters, whose ``Ref`` the config area aliases its ports onto.
_CONFIG_SERVICES: tuple[type[Any], ...] = (
    SecretStore,
    WorkSourceRecordStore,
    RepositoryRecordStore,
    CheckDefinitionStore,
    ForgeRecordStore,
    CredentialRecordStore,
    SecretReferrersStore,
    ForgeReferrersStore,
    CredentialReferrersStore,
    ConfigChangeStore,
    ConfigApplyStore,
    ConfigImportStore,
    ConfigRevisionsStore,
)

#: The tenant keys registered as factories rather than services.
_TENANT_FACTORY_KEYS: tuple[type[Any], ...] = (ScopedConnections,)


def scoped_connections(connections: HubStoreConnections, scope: StoreScope) -> ScopedConnections:
    """The tenant's scoped connections: the one seam a tenant adapter reads and writes through."""
    return connections.scoped(scope)


def register_tenant(registry: Registry) -> Ref[InvitationStore]:
    """Declare the tenant's scoped connections, its transaction primitives — answering ``IHubTransactions`` and
    ``IHubReadUnits`` — and its invitation store once per tenant, handing back the invitation store's ``Ref``, which
    the identity area's write port aliases."""
    registry.factory(scoped_connections, lifetime=Lifetime.TENANT)
    refs = StoreRefs({each: registry.service(each, lifetime=Lifetime.TENANT) for each in _TENANT_SERVICES})
    registry.alias(port(IHubTransactions), refs.of(HubTransactions))
    registry.alias(port(IHubReadUnits), refs.of(HubReadUnits))
    return refs.of(InvitationStore)


def register_tenant_absent(registry: Registry) -> None:
    """Declare every tenant adapter and the transaction ports absent, for the store-free graph."""
    for missing in (*_TENANT_FACTORY_KEYS, *_TENANT_SERVICES, IHubTransactions, IHubReadUnits):
        registry.absent(port(missing), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)


#: The chunk-seam adapters, one per chunk concept, whose ``Ref`` the chunk area aliases each concept's ports onto.
_CHUNK_SERVICES: tuple[type[Any], ...] = (
    ChunkFactsStore,
    ChunkRecordStore,
    ChunkLifecycleStore,
    ChunkWorkRefsStore,
    ChunkQueueStore,
    ChunkRouteStore,
    ChunkMovementStore,
    ChunkArtifactsStore,
    ChunkQuestionsStore,
    ChunkDecisionsStore,
    ChunkEscalationsStore,
    ChunkEventsStore,
    ChunkUsageStore,
    ChunkDeliveryStore,
    ChunkHubExecStore,
    ChunkDependenciesStore,
    ChunkRunnerRequeuesStore,
)


@adapter_model
@dataclass(frozen=True)
class ChunkStoreRefs:
    """The ``Ref`` of each chunk-seam adapter, named for the chunk concept whose ports it fills."""

    facts: Ref[ChunkFactsStore]
    record: Ref[ChunkRecordStore]
    lifecycle: Ref[ChunkLifecycleStore]
    work_refs: Ref[ChunkWorkRefsStore]
    queue: Ref[ChunkQueueStore]
    route: Ref[ChunkRouteStore]
    movement: Ref[ChunkMovementStore]
    artifacts: Ref[ChunkArtifactsStore]
    questions: Ref[ChunkQuestionsStore]
    decisions: Ref[ChunkDecisionsStore]
    escalations: Ref[ChunkEscalationsStore]
    events: Ref[ChunkEventsStore]
    usage: Ref[ChunkUsageStore]
    delivery: Ref[ChunkDeliveryStore]
    hub_exec: Ref[ChunkHubExecStore]
    dependencies: Ref[ChunkDependenciesStore]
    runner_requeues: Ref[ChunkRunnerRequeuesStore]


@adapter_model
@dataclass(frozen=True)
class ChunkOperationsRefs:
    """The ``Ref`` of each adapter the chunk operations' areas alias their ports onto."""

    chunks: ChunkStoreRefs
    work_items: Ref[WorkItemStore]
    flows: Ref[FlowStore]
    acts: Ref[ActStore]


def register_chunk_operations(registry: Registry) -> ChunkOperationsRefs:
    """Declare the tenant's chunk-seam adapters, hub work-item store, flow store and act store once per tenant, handing
    back the ``Ref`` of each, which the chunk, operations, work-items and accountability areas' ports alias."""
    refs = StoreRefs({each: registry.service(each, lifetime=Lifetime.TENANT) for each in _CHUNK_SERVICES})
    return ChunkOperationsRefs(
        chunks=ChunkStoreRefs(
            facts=refs.of(ChunkFactsStore),
            record=refs.of(ChunkRecordStore),
            lifecycle=refs.of(ChunkLifecycleStore),
            work_refs=refs.of(ChunkWorkRefsStore),
            queue=refs.of(ChunkQueueStore),
            route=refs.of(ChunkRouteStore),
            movement=refs.of(ChunkMovementStore),
            artifacts=refs.of(ChunkArtifactsStore),
            questions=refs.of(ChunkQuestionsStore),
            decisions=refs.of(ChunkDecisionsStore),
            escalations=refs.of(ChunkEscalationsStore),
            events=refs.of(ChunkEventsStore),
            usage=refs.of(ChunkUsageStore),
            delivery=refs.of(ChunkDeliveryStore),
            hub_exec=refs.of(ChunkHubExecStore),
            dependencies=refs.of(ChunkDependenciesStore),
            runner_requeues=refs.of(ChunkRunnerRequeuesStore),
        ),
        work_items=registry.service(WorkItemStore, lifetime=Lifetime.TENANT),
        flows=registry.factory(tenant_flows, lifetime=Lifetime.TENANT),
        acts=registry.service(ActStore, lifetime=Lifetime.TENANT),
    )


def register_chunk_operations_absent(registry: Registry) -> None:
    """Declare the chunk operations' adapters absent, for the store-free graph."""
    for missing in (*_CHUNK_SERVICES, WorkItemStore, FlowStore, ActStore):
        registry.absent(port(missing), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)


@adapter_model
@dataclass(frozen=True)
class GardenAuthoringRefs:
    """The ``Ref`` of each garden authoring adapter, named for the garden area's port family it fills."""

    scopes: Ref[ScopeStore]
    routines: Ref[RoutineStore]
    routine_scopes: Ref[RoutineScopeStore]
    proposals: Ref[GardenProposalStore]
    closures: Ref[GardenProposalClosureStore]
    finding_sets: Ref[FindingSetStore]
    run_contexts: Ref[RunContextStore]


def register_garden_authoring(registry: Registry) -> GardenAuthoringRefs:
    """Declare the tenant's garden authoring adapters, handing back the ``Ref`` of each, which the garden area's ports
    alias."""
    refs = StoreRefs({each: registry.service(each, lifetime=Lifetime.TENANT) for each in _GARDEN_AUTHORING_SERVICES})
    return GardenAuthoringRefs(
        scopes=refs.of(ScopeStore),
        routines=refs.of(RoutineStore),
        routine_scopes=refs.of(RoutineScopeStore),
        proposals=refs.of(GardenProposalStore),
        closures=refs.of(GardenProposalClosureStore),
        finding_sets=refs.of(FindingSetStore),
        run_contexts=refs.of(RunContextStore),
    )


def register_garden_authoring_absent(registry: Registry) -> None:
    """Declare the tenant's garden authoring adapters absent, for the store-free graph."""
    for missing in _GARDEN_AUTHORING_SERVICES:
        registry.absent(port(missing), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)


@adapter_model
@dataclass(frozen=True)
class GardenMaterializationRefs:
    """The ``Ref`` of each garden delivery adapter, named for the garden area's port family it fills."""

    delivery: Ref[GardenDeliveryStore]
    review_findings: Ref[ReviewFindingsStore]


def register_garden_materialization(registry: Registry) -> GardenMaterializationRefs:
    """Declare the tenant's garden delivery adapters, handing back the ``Ref`` of each, which the garden area's
    delivery ports alias."""
    refs = StoreRefs(
        {each: registry.service(each, lifetime=Lifetime.TENANT) for each in _GARDEN_MATERIALIZATION_SERVICES}
    )
    return GardenMaterializationRefs(
        delivery=refs.of(GardenDeliveryStore), review_findings=refs.of(ReviewFindingsStore)
    )


def register_garden_materialization_absent(registry: Registry) -> None:
    """Declare the tenant's garden delivery adapters absent, for the store-free graph."""
    for missing in _GARDEN_MATERIALIZATION_SERVICES:
        registry.absent(port(missing), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)


@adapter_model
@dataclass(frozen=True)
class GardenRunsRefs:
    """The ``Ref`` of each garden run-read adapter, named for the garden area's port family it fills."""

    trends: Ref[GardenTrendStore]
    sweeps: Ref[GardenSweepsStore]
    runs: Ref[GardenRunStore]


def register_garden_runs(registry: Registry) -> GardenRunsRefs:
    """Declare the tenant's garden run-read adapters, handing back the ``Ref`` of each, which the garden area's ports
    alias."""
    refs = StoreRefs({each: registry.service(each, lifetime=Lifetime.TENANT) for each in _GARDEN_RUNS_SERVICES})
    return GardenRunsRefs(
        trends=refs.of(GardenTrendStore), sweeps=refs.of(GardenSweepsStore), runs=refs.of(GardenRunStore)
    )


def register_garden_runs_absent(registry: Registry) -> None:
    """Declare the tenant's garden run-read adapters absent, for the store-free graph."""
    for missing in _GARDEN_RUNS_SERVICES:
        registry.absent(port(missing), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)


#: The cadence adapters, whose ``Ref`` the cadence area aliases its ports onto.
_CADENCE_SERVICES: tuple[type[Any], ...] = (CadenceStore, ErrandRunsStore)


@adapter_model
@dataclass(frozen=True)
class CadenceRefs:
    """The ``Ref`` of each cadence adapter, named for the port family the cadence area aliases onto it."""

    cadences: Ref[CadenceStore]
    runs: Ref[ErrandRunsStore]


def register_cadence(registry: Registry) -> CadenceRefs:
    """Declare the tenant's cadence adapters, handing back the ``Ref`` of each, which the cadence area's ports alias."""
    refs = StoreRefs({each: registry.service(each, lifetime=Lifetime.TENANT) for each in _CADENCE_SERVICES})
    return CadenceRefs(cadences=refs.of(CadenceStore), runs=refs.of(ErrandRunsStore))


def register_cadence_absent(registry: Registry) -> None:
    """Declare the tenant's cadence adapters absent, for the store-free graph."""
    for missing in _CADENCE_SERVICES:
        registry.absent(port(missing), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)


#: The observability adapters, whose ``Ref`` the observability area aliases its ports onto.
_OBSERVABILITY_SERVICES: tuple[type[Any], ...] = (
    TranscriptSegmentStore,
    TranscriptEventStore,
    AnalyticsEventQueryStore,
    AnalyticsOperationalStore,
    EnvTimelineStore,
    ForgeAnnotationStore,
)


@adapter_model
@dataclass(frozen=True)
class ObservabilityRefs:
    """The ``Ref`` of each observability adapter, named for the observability area's port family it fills."""

    segments: Ref[TranscriptSegmentStore]
    events: Ref[TranscriptEventStore]
    event_queries: Ref[AnalyticsEventQueryStore]
    operational: Ref[AnalyticsOperationalStore]
    env_timeline: Ref[EnvTimelineStore]
    annotations: Ref[ForgeAnnotationStore]
    #: The hub half of the invariant checker, one per process.
    invariants: Ref[HubInvariants]


def hub_invariant_checker(connections: HubStoreConnections, clock: IClock) -> HubInvariants:
    """The hub half of the invariant checker over ``connections``. Every check runs in one read transaction, so each
    tenant's reads are built over the scoped connections the half hands them, never resolved from a tenant scope."""

    def tenant_reads(scoped: ScopedConnections) -> TenantReads:
        return TenantReads(ChunkFactsStore(scoped, clock), ChunkRecordStore(scoped, clock), tenant_flows(scoped, clock))

    return HubInvariants(connections, tenant_reads, clock)


def register_invariant_checker(registry: Registry) -> Ref[HubInvariants]:
    """Declare the process's invariant checker over the registered connections and clock, handing back its ``Ref``."""
    return registry.factory(hub_invariant_checker, lifetime=Lifetime.PROCESS)


def register_observability(registry: Registry) -> ObservabilityRefs:
    """Declare the tenant's observability adapters and the process's invariant checker, handing back the ``Ref`` of
    each, which the observability area's ports alias."""
    refs = StoreRefs({each: registry.service(each, lifetime=Lifetime.TENANT) for each in _OBSERVABILITY_SERVICES})
    return ObservabilityRefs(
        segments=refs.of(TranscriptSegmentStore),
        events=refs.of(TranscriptEventStore),
        event_queries=refs.of(AnalyticsEventQueryStore),
        operational=refs.of(AnalyticsOperationalStore),
        env_timeline=refs.of(EnvTimelineStore),
        annotations=refs.of(ForgeAnnotationStore),
        invariants=register_invariant_checker(registry),
    )


def register_observability_absent(registry: Registry) -> None:
    """Declare the observability adapters and the invariant checker absent, for the store-free graph."""
    for missing in _OBSERVABILITY_SERVICES:
        registry.absent(port(missing), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)
    registry.absent(port(HubInvariants), lifetime=Lifetime.PROCESS, label=STORE_UNAVAILABLE)


#: The tenant directory, deletion-fact and closed-tenant unit adapters, once per hub over the borrowed connections.
_TENANCY_SERVICES: tuple[type[Any], ...] = (
    TenantAdministrationStore,
    TenantTeardownStore,
    ClosedTenantUnits,
)

#: Every process key registered, for the store-free graph to declare absent.
_PROCESS_KEYS: tuple[type[Any], ...] = (
    HubScopedReads,
    IReadUsageCorpus,
    IReadFlowLinesCorpus,
    IReadCloseIntentCorpus,
    IReadCadenceCorpus,
    IReadDerivationCorpus,
    IReadWorkRefsCorpus,
    IInvitationTokenReads,
    HubEventLogStore,
    IReadOpenTenants,
    IStoreStatusReader,
    ReadinessService,
)


def usage_corpus(reads: HubScopedReads) -> IReadUsageCorpus:
    """The hub-scoped reads' usage corpus, as its port."""
    return reads.corpus


def flow_lines_corpus(reads: HubScopedReads) -> IReadFlowLinesCorpus:
    """The hub-scoped reads' flow-line change probe, as its port."""
    return reads.corpus


def close_intent_corpus(reads: HubScopedReads) -> IReadCloseIntentCorpus:
    """The hub-scoped reads' pending close intents, as their port."""
    return reads.corpus


def cadence_corpus(reads: HubScopedReads) -> IReadCadenceCorpus:
    """The hub-scoped reads' live-cadence corpus, as its port."""
    return reads.corpus


def derivation_corpus(reads: HubScopedReads) -> IReadDerivationCorpus:
    """The hub-scoped reads' derivation corpus, as its port."""
    return reads.corpus


def work_refs_corpus(reads: HubScopedReads) -> IReadWorkRefsCorpus:
    """The hub-scoped reads' work-ref corpus, as its port."""
    return reads.corpus


def invitation_token_reads(reads: HubScopedReads) -> IInvitationTokenReads:
    """The hub-scoped reads' invitation-token reads, as their port."""
    return reads.invitations


def open_tenant_reads(reads: HubScopedReads) -> IReadOpenTenants:
    """The hub-scoped reads' open-tenant read, as its port."""
    return reads.tenants


def store_status_reader(engine: Engine) -> IStoreStatusReader:
    """Reads the borrowed engine's reachability and applied revision."""
    return store_factories.store_status_reader(engine)


def readiness_service(reader: IStoreStatusReader, config: HubConfig) -> ReadinessService:
    """The hub's readiness: the store's status against the head revision this build's migration tree carries."""
    head = MigrationRunner(script_location=MIGRATIONS_DIR, url=config.db_url).script_head()
    return ReadinessService(reader=reader, expected_revision=head)


def invitation_writers() -> InvitationWriters:
    """Opens a tenant's invitation writer: the invitation store, over the tenant's connections."""
    return InvitationStore


def machine_credential_reads(reads: HubScopedReads) -> MachineCredentialReads:
    """The aggregate's canonical pre-admission credential reads."""
    return reads.credentials


def register_process(registry: Registry) -> Ref[HubEventLogStore]:
    """Declare every hub-level adapter once per process — the open-tenant read, and the store status reader and the
    readiness over it among them — handing back the hub event log's ``Ref``, which the observability area's hub event
    log ports alias."""
    registry.factory(build_hub_scoped_reads, lifetime=Lifetime.PROCESS)
    credentials = registry.factory(machine_credential_reads, lifetime=Lifetime.PROCESS)
    registry.optional(port(MachineCredentialReads), credentials, lifetime=Lifetime.PROCESS)
    registry.factory(usage_corpus, lifetime=Lifetime.PROCESS)
    registry.factory(flow_lines_corpus, lifetime=Lifetime.PROCESS)
    for corpus in (close_intent_corpus, cadence_corpus, derivation_corpus, work_refs_corpus):
        registry.factory(corpus, lifetime=Lifetime.PROCESS)
    registry.factory(invitation_token_reads, lifetime=Lifetime.PROCESS)
    registry.factory(invitation_writers, lifetime=Lifetime.PROCESS)
    registry.factory(open_tenant_reads, lifetime=Lifetime.PROCESS)
    registry.factory(store_status_reader, lifetime=Lifetime.PROCESS)
    readiness = registry.factory(readiness_service, lifetime=Lifetime.PROCESS)
    registry.optional(port(ReadinessService), readiness, lifetime=Lifetime.PROCESS)
    return registry.service(HubEventLogStore, lifetime=Lifetime.PROCESS)


def register_process_absent(registry: Registry) -> None:
    """Declare every hub-level adapter absent, for the store-free graph."""
    for missing in _PROCESS_KEYS:
        registry.absent(port(missing), lifetime=Lifetime.PROCESS, label=STORE_UNAVAILABLE)
    registry.optional(port(MachineCredentialReads), None, lifetime=Lifetime.PROCESS)
    registry.optional(port(ReadinessService), None, lifetime=Lifetime.PROCESS)
    # A callable alias keys the opener, so it is named as its key rather than as a class.
    registry.absent(port(cast("type[Any]", InvitationWriters)), lifetime=Lifetime.PROCESS, label=STORE_UNAVAILABLE)


@adapter_model
@dataclass(frozen=True)
class TenancyRefs:
    """The ``Ref`` of each tenancy adapter, which the tenancy area's ports alias."""

    directory: Ref[TenantAdministrationStore]
    teardowns: Ref[TenantTeardownStore]
    units: Ref[ClosedTenantUnits]


def register_tenancy(registry: Registry) -> TenancyRefs:
    """Declare the tenant directory, deletion-fact and closed-tenant unit adapters once per process, handing back the
    ``Ref`` of each."""
    refs = StoreRefs({each: registry.service(each, lifetime=Lifetime.PROCESS) for each in _TENANCY_SERVICES})
    return TenancyRefs(
        directory=refs.of(TenantAdministrationStore),
        teardowns=refs.of(TenantTeardownStore),
        units=refs.of(ClosedTenantUnits),
    )


def register_tenancy_absent(registry: Registry) -> None:
    """Declare the tenancy adapters absent, for the store-free graph."""
    for missing in _TENANCY_SERVICES:
        registry.absent(port(missing), lifetime=Lifetime.PROCESS, label=STORE_UNAVAILABLE)


def trace_store(
    connections: HubStoreConnections,
    hub_events: HubEventLogStore,
    reads: HubScopedReads,
    hydration: StepHydrations,
    tenants: OpenTenants,
) -> TraceStore:
    """The trace export's store over the hub's corpus, completing each chunk's facts through its tenant's hydration."""
    return TraceStore(
        connections, hub_events=hub_events, corpus=reads.corpus, hydration=hydration, tenant_name=tenants.name
    )


def egress_events(reads: HubScopedReads) -> IReadEgressEvents:
    """The hub-scoped reads' egress event corpus, as its port."""
    return reads.corpus


@adapter_model
@dataclass(frozen=True)
class ExportRefs:
    """The ``Ref`` of each trace and egress adapter, named for the observability area's port it fills."""

    trace: Ref[TraceStore]
    egress: Ref[EgressStore]
    project_labels: Ref[ProjectLabels]


#: The process keys the export registrations declare.
_EXPORT_PROCESS_KEYS: tuple[type[Any], ...] = (TraceStore, EgressStore, IReadEgressEvents)


def register_exports(registry: Registry) -> ExportRefs:
    """Declare the trace and egress stores and the egress event corpus once per process, and each tenant's project
    labels, handing back the ``Ref`` of each the observability area aliases."""
    registry.factory(egress_events, lifetime=Lifetime.PROCESS)
    return ExportRefs(
        trace=registry.factory(trace_store, lifetime=Lifetime.PROCESS),
        egress=registry.service(EgressStore, lifetime=Lifetime.PROCESS),
        project_labels=registry.service(ProjectLabels, lifetime=Lifetime.TENANT),
    )


def register_exports_absent(registry: Registry) -> None:
    """Declare the trace and egress adapters absent, for the store-free graph."""
    for missing in _EXPORT_PROCESS_KEYS:
        registry.absent(port(missing), lifetime=Lifetime.PROCESS, label=STORE_UNAVAILABLE)
    registry.absent(port(ProjectLabels), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)


@adapter_model
@dataclass(frozen=True)
class ConfigRefs:
    """The ``Ref`` of each configured-record adapter, named for the config area's port it fills."""

    work_sources: Ref[WorkSourceRecordStore]
    repositories: Ref[RepositoryRecordStore]
    checks: Ref[CheckDefinitionStore]
    forges: Ref[ForgeRecordStore]
    credentials: Ref[CredentialRecordStore]
    secrets: Ref[SecretStore]
    secret_references: Ref[SecretReferrersStore]
    forge_references: Ref[ForgeReferrersStore]
    credential_references: Ref[CredentialReferrersStore]
    changes: Ref[ConfigChangeStore]
    apply_writer: Ref[ConfigApplyStore]
    import_writer: Ref[ConfigImportStore]
    revisions: Ref[ConfigRevisionsStore]


def register_config(registry: Registry) -> ConfigRefs:
    """Declare the tenant's configured-record adapters, handing back the ``Ref`` of each, which the config area's ports
    alias."""
    refs = StoreRefs({each: registry.service(each, lifetime=Lifetime.TENANT) for each in _CONFIG_SERVICES})
    return ConfigRefs(
        work_sources=refs.of(WorkSourceRecordStore),
        repositories=refs.of(RepositoryRecordStore),
        checks=refs.of(CheckDefinitionStore),
        forges=refs.of(ForgeRecordStore),
        credentials=refs.of(CredentialRecordStore),
        secrets=refs.of(SecretStore),
        secret_references=refs.of(SecretReferrersStore),
        forge_references=refs.of(ForgeReferrersStore),
        credential_references=refs.of(CredentialReferrersStore),
        changes=refs.of(ConfigChangeStore),
        apply_writer=refs.of(ConfigApplyStore),
        import_writer=refs.of(ConfigImportStore),
        revisions=refs.of(ConfigRevisionsStore),
    )


def register_config_absent(registry: Registry) -> None:
    """Declare the tenant's configured-record adapters absent, for the store-free graph."""
    for missing in _CONFIG_SERVICES:
        registry.absent(port(missing), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)


def register_findings(registry: Registry) -> Ref[FindingStore]:
    """Declare the tenant's finding adapter."""
    return registry.service(FindingStore, lifetime=Lifetime.TENANT)


def register_findings_absent(registry: Registry) -> None:
    """Declare the tenant's finding adapter absent, for the store-free graph."""
    registry.absent(port(FindingStore), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)


def register_mark_icons(registry: Registry) -> Ref[MarkIconStore]:
    """Declare the tenant's mark-icon adapter."""
    return registry.service(MarkIconStore, lifetime=Lifetime.TENANT)


def register_mark_icons_absent(registry: Registry) -> None:
    """Declare the tenant's mark-icon adapter absent, for the store-free graph."""
    registry.absent(port(MarkIconStore), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)


def register_graphs(registry: Registry) -> Ref[GraphStore]:
    """Declare the tenant's graph adapter."""
    return registry.service(GraphStore, lifetime=Lifetime.TENANT)


def register_graphs_absent(registry: Registry) -> None:
    """Declare the tenant's graph adapter absent, for the store-free graph."""
    registry.absent(port(GraphStore), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)


#: The project-area adapters, whose ``Ref`` the projects area aliases its ports onto.
_PROJECT_SERVICES: tuple[type[Any], ...] = (ProjectStore, ProjectLinkStore, ProjectPositionStore, ChunkTargetsStore)


@adapter_model
@dataclass(frozen=True)
class ProjectRefs:
    """The ``Ref`` of each project-area adapter, named for the projects area's port it fills."""

    projects: Ref[ProjectStore]
    links: Ref[ProjectLinkStore]
    positions: Ref[ProjectPositionStore]
    chunk_targets: Ref[ChunkTargetsStore]


def register_projects(registry: Registry) -> ProjectRefs:
    """Declare the tenant's project adapters, handing back the ``Ref`` of each, which the area's ports alias."""
    refs = StoreRefs({each: registry.service(each, lifetime=Lifetime.TENANT) for each in _PROJECT_SERVICES})
    return ProjectRefs(
        projects=refs.of(ProjectStore),
        links=refs.of(ProjectLinkStore),
        positions=refs.of(ProjectPositionStore),
        chunk_targets=refs.of(ChunkTargetsStore),
    )


def register_projects_absent(registry: Registry) -> None:
    """Declare the tenant's project adapters absent, for the store-free graph."""
    for missing in _PROJECT_SERVICES:
        registry.absent(port(missing), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)


#: The urgency adapters the urgency area aliases its ports onto.
_URGENCY_SERVICES: tuple[type[Any], ...] = (UrgencyStore, UrgencyOrderStore, TenantSettingsStore, UrgencyChunksStore)


@adapter_model
@dataclass(frozen=True)
class UrgencyRefs:
    """The ``Ref`` of each urgency adapter, named for the port family the urgency area aliases onto it."""

    urgencies: Ref[UrgencyStore]
    order: Ref[UrgencyOrderStore]
    settings: Ref[TenantSettingsStore]
    chunks: Ref[UrgencyChunksStore]


def register_urgency(registry: Registry) -> UrgencyRefs:
    """Declare the tenant's urgency adapters, handing back the ``Ref`` of each, which the urgency area's ports alias."""
    refs = StoreRefs({each: registry.service(each, lifetime=Lifetime.TENANT) for each in _URGENCY_SERVICES})
    return UrgencyRefs(
        urgencies=refs.of(UrgencyStore),
        order=refs.of(UrgencyOrderStore),
        settings=refs.of(TenantSettingsStore),
        chunks=refs.of(UrgencyChunksStore),
    )


def register_urgency_absent(registry: Registry) -> None:
    """Declare the tenant's urgency adapters absent, for the store-free graph."""
    for missing in _URGENCY_SERVICES:
        registry.absent(port(missing), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)


#: The fleet registry adapters, whose ``Ref`` the runners area aliases its ports onto.
_FLEET_SERVICES: tuple[type[Any], ...] = (RunnerRegistryStore, HostRegistryStore)


@adapter_model
@dataclass(frozen=True)
class FleetRefs:
    """The ``Ref`` of each fleet registry adapter, named for the runners area's port family it fills."""

    runners: Ref[RunnerRegistryStore]
    hosts: Ref[HostRegistryStore]


def register_fleet(registry: Registry) -> FleetRefs:
    """Declare the tenant's runner and host registry adapters, handing back the ``Ref`` of each, which the runners
    area's ports alias."""
    refs = StoreRefs({each: registry.service(each, lifetime=Lifetime.TENANT) for each in _FLEET_SERVICES})
    return FleetRefs(runners=refs.of(RunnerRegistryStore), hosts=refs.of(HostRegistryStore))


def register_fleet_absent(registry: Registry) -> None:
    """Declare the tenant's fleet registry adapters absent, for the store-free graph."""
    for missing in _FLEET_SERVICES:
        registry.absent(port(missing), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)


def register_narrowed_reads(registry: Registry) -> None:
    """Declare the tenant's opener of narrowed reads."""
    opener = registry.service(NarrowedReadsOpener, lifetime=Lifetime.TENANT)
    registry.alias(port(INarrowedReadsOpener), opener)


def register_narrowed_reads_absent(registry: Registry) -> None:
    """Declare the opener absent, for the store-free graph."""
    for missing in (NarrowedReadsOpener, INarrowedReadsOpener):
        registry.absent(port(missing), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)
