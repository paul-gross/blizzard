"""Every port of an adapter is one object, and every process value a tenant scope resolves is the process's.

Each port an adapter is registered under resolves, in a tenant's container scope, to that adapter's instance; each
process port resolves to the process scope's adapter; and a tenant scope shares the process scope's values rather than
holding a second copy."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from tests.support.chunk_stores import tenant_chunk_stores
from winter_fleet.foundation.registry.scopes import Resolver
from winter_fleet.hub.delivery.action_registry import HubActions
from winter_fleet.hub.documents.codec import IConfigCodec
from winter_fleet.hub.domain.cadence.ports import (
    IReadCadenceRepository,
    IReadErrandRunsRepository,
    IWriteCadenceRepository,
)
from winter_fleet.hub.domain.chunk.ingest import IWorkItemProjectRead
from winter_fleet.hub.domain.chunk.ports.artifacts import IReadChunkArtifactsRepository, IWriteChunkArtifactsRepository
from winter_fleet.hub.domain.chunk.ports.decisions import IReadChunkDecisionsRepository, IWriteChunkDecisionsRepository
from winter_fleet.hub.domain.chunk.ports.delivery import IReadChunkDeliveryRepository, IWriteChunkDeliveryRepository
from winter_fleet.hub.domain.chunk.ports.dependencies import (
    IReadChunkDependenciesRepository,
    IWriteChunkDependenciesRepository,
)
from winter_fleet.hub.domain.chunk.ports.escalations import (
    IReadChunkEscalationsRepository,
    IWriteChunkEscalationsRepository,
)
from winter_fleet.hub.domain.chunk.ports.events import IReadChunkEventsRepository, IWriteChunkEventsRepository
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.flow_submissions import IReadChunkFlowSubmissions
from winter_fleet.hub.domain.chunk.ports.hub_exec import IReadChunkHubExecRepository, IWriteChunkHubExecRepository
from winter_fleet.hub.domain.chunk.ports.lifecycle import IReadChunkLifecycleRepository, IWriteChunkLifecycleRepository
from winter_fleet.hub.domain.chunk.ports.movement import IReadChunkMovementRepository, IWriteChunkMovementRepository
from winter_fleet.hub.domain.chunk.ports.questions import IReadChunkQuestionsRepository, IWriteChunkQuestionsRepository
from winter_fleet.hub.domain.chunk.ports.queue import IReadChunkQueueRepository, IWriteChunkQueueRepository
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository, IWriteChunkRecordRepository
from winter_fleet.hub.domain.chunk.ports.route import IReadChunkRouteRepository, IWriteChunkRouteRepository
from winter_fleet.hub.domain.chunk.ports.usage import IReadChunkUsageRepository, IWriteChunkUsageRepository
from winter_fleet.hub.domain.chunk.ports.work_refs import IReadChunkWorkRefsRepository, IWriteChunkWorkRefsRepository
from winter_fleet.hub.domain.delivery.ports.flows import IReadFlows, IReadFlowViews, IWriteFlows
from winter_fleet.hub.domain.garden.delivery.materialize import (
    IReadGardenDeliveryRepository,
    IWriteGardenDeliveryRepository,
)
from winter_fleet.hub.domain.garden.findings.model import IReadFindingRepository, IWriteFindingRepository
from winter_fleet.hub.domain.garden.review.materialize import (
    IReadReviewFindingsRepository,
    IWriteReviewFindingsRepository,
)
from winter_fleet.hub.domain.graph.actions import HubActionCatalogue
from winter_fleet.hub.domain.graph.model import (
    IReadGraphBodies,
    IReadGraphRepository,
    IReadNodeExecutors,
    IWriteGraphRepository,
)
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions
from winter_fleet.hub.domain.observability.analytics.events import IReadTranscriptEvents, IWriteTranscriptEvents
from winter_fleet.hub.domain.observability.analytics.operational import IReadOperationalAnalytics
from winter_fleet.hub.domain.observability.analytics.queries import IReadAnalyticsEventQueries
from winter_fleet.hub.domain.observability.egress.repository import IReadEgress, IWriteEgressCursor
from winter_fleet.hub.domain.observability.env_timeline import IReadEnvTimelineFacts
from winter_fleet.hub.domain.observability.forge_status import IReadAnnotatedSources, IWriteAnnotatedSources
from winter_fleet.hub.domain.observability.hub_events import IReadHubEventLog, IWriteHubEventLog
from winter_fleet.hub.domain.observability.invariants import IHubInvariantChecker
from winter_fleet.hub.domain.observability.tracing.repository import (
    IReadProjectLabels,
    IReadTraceStatus,
    IReadTraceSteps,
    IWriteTraceCursor,
)
from winter_fleet.hub.domain.observability.transcripts import (
    IReadTranscriptSegments,
    IWriteTranscriptSegments,
)
from winter_fleet.hub.domain.operations.delete import IHubItemWithdrawals
from winter_fleet.hub.domain.projects.bulk_resolve import IBulkProjectLookup
from winter_fleet.hub.domain.projects.links import IReadProjectLinks, IWriteProjectLinks
from winter_fleet.hub.domain.projects.model import IReadProjectRepository, IWriteProjectRepository
from winter_fleet.hub.domain.projects.order import IReadProjectPositions, IWriteProjectPositions
from winter_fleet.hub.domain.projects.targets import IReadChunkTargets, IWriteChunkTargets
from winter_fleet.hub.domain.runners.host import IReadHostRegistry, IWriteHostRegistry
from winter_fleet.hub.domain.runners.registration import IReadRunnerRegistry, IWriteRunnerRegistry
from winter_fleet.hub.domain.urgency.ports import (
    IReadTenantSettings,
    IReadUrgencyChunks,
    IReadUrgencyOrder,
    IReadUrgencyRepository,
    IWriteTenantSettings,
    IWriteUrgencyChunks,
    IWriteUrgencyOrder,
    IWriteUrgencyRepository,
)
from winter_fleet.hub.domain.work_items.ports import IReadWorkItemRepository, IWriteWorkItemRepository
from winter_fleet.hub.graphs import PackagedGraphs
from winter_fleet.hub.store.internal.analytics_event_query_store import AnalyticsEventQueryStore
from winter_fleet.hub.store.internal.analytics_operational_store import AnalyticsOperationalStore
from winter_fleet.hub.store.internal.cadence_store import CadenceStore
from winter_fleet.hub.store.internal.chunk_targets_store import ChunkTargetsStore
from winter_fleet.hub.store.internal.config_apply_store import ConfigApplyStore
from winter_fleet.hub.store.internal.config_change_store import ConfigChangeStore
from winter_fleet.hub.store.internal.config_import_store import ConfigImportStore
from winter_fleet.hub.store.internal.config_revisions_store import ConfigRevisionsStore
from winter_fleet.hub.store.internal.credential_record_store import CredentialRecordStore
from winter_fleet.hub.store.internal.credential_referrers import CredentialReferrersStore
from winter_fleet.hub.store.internal.egress_store import EgressStore
from winter_fleet.hub.store.internal.env_timeline_store import EnvTimelineStore
from winter_fleet.hub.store.internal.errand_runs_store import ErrandRunsStore
from winter_fleet.hub.store.internal.finding_store import FindingStore
from winter_fleet.hub.store.internal.flow_store import FlowStore
from winter_fleet.hub.store.internal.forge_annotation_store import ForgeAnnotationStore
from winter_fleet.hub.store.internal.forge_record_store import ForgeRecordStore
from winter_fleet.hub.store.internal.forge_referrers import ForgeReferrersStore
from winter_fleet.hub.store.internal.garden_delivery_store import GardenDeliveryStore
from winter_fleet.hub.store.internal.garden_proposal_closure_store import GardenProposalClosureStore
from winter_fleet.hub.store.internal.garden_proposal_store import GardenProposalStore
from winter_fleet.hub.store.internal.graph_store import GraphStore
from winter_fleet.hub.store.internal.host_registry_store import HostRegistryStore
from winter_fleet.hub.store.internal.hub_event_log_store import HubEventLogStore
from winter_fleet.hub.store.internal.invariants import HubInvariants
from winter_fleet.hub.store.internal.invitation_store import InvitationStore
from winter_fleet.hub.store.internal.project_link_store import ProjectLinkStore
from winter_fleet.hub.store.internal.project_position_store import ProjectPositionStore
from winter_fleet.hub.store.internal.project_store import ProjectStore
from winter_fleet.hub.store.internal.repository_record_store import RepositoryRecordStore
from winter_fleet.hub.store.internal.review_findings_store import ReviewFindingsStore
from winter_fleet.hub.store.internal.runner_registry_store import RunnerRegistryStore
from winter_fleet.hub.store.internal.secret_referrers import SecretReferrersStore
from winter_fleet.hub.store.internal.secret_store import SecretStore
from winter_fleet.hub.store.internal.tenant_settings_store import TenantSettingsStore
from winter_fleet.hub.store.internal.trace_store import ProjectLabels, TraceStore
from winter_fleet.hub.store.internal.transcript_event_store import TranscriptEventStore
from winter_fleet.hub.store.internal.transcript_segment_store import TranscriptSegmentStore
from winter_fleet.hub.store.internal.urgency_chunks_store import UrgencyChunksStore
from winter_fleet.hub.store.internal.urgency_store import UrgencyOrderStore, UrgencyStore
from winter_fleet.hub.store.internal.work_item_store import WorkItemStore
from winter_fleet.hub.store.internal.work_source_record_store import WorkSourceRecordStore
from winter_fleet.hub.store.scoped import ScopedConnections
from winter_fleet.hub.store.transactions import HubTransactions
from winter_fleet.hub.system_artifacts import PackagedSystemArtifacts

#: Each adapter the tenant scope owns, and the ports it is registered under.
ADAPTER_PORTS: Mapping[type[Any], tuple[type[Any], ...]] = {
    ScopedConnections: (),
    HubTransactions: (IHubTransactions,),
    ProjectStore: (IReadProjectRepository, IWriteProjectRepository, IBulkProjectLookup),
    ProjectLinkStore: (IReadProjectLinks, IWriteProjectLinks),
    RunnerRegistryStore: (IReadRunnerRegistry, IWriteRunnerRegistry),
    HostRegistryStore: (IReadHostRegistry, IWriteHostRegistry),
    WorkItemStore: (IReadWorkItemRepository, IWriteWorkItemRepository, IHubItemWithdrawals, IWorkItemProjectRead),
    CadenceStore: (IReadCadenceRepository, IWriteCadenceRepository),
    ErrandRunsStore: (IReadErrandRunsRepository,),
    GardenProposalStore: (),
    GardenDeliveryStore: (IReadGardenDeliveryRepository, IWriteGardenDeliveryRepository),
    ReviewFindingsStore: (IReadReviewFindingsRepository, IWriteReviewFindingsRepository),
    GardenProposalClosureStore: (),
    SecretStore: (),
    WorkSourceRecordStore: (),
    RepositoryRecordStore: (),
    ForgeRecordStore: (),
    CredentialRecordStore: (),
    FlowStore: (IReadChunkFlowSubmissions, IReadFlows, IReadFlowViews, IWriteFlows),
    SecretReferrersStore: (),
    ForgeReferrersStore: (),
    CredentialReferrersStore: (),
    ConfigChangeStore: (),
    ChunkTargetsStore: (IReadChunkTargets, IWriteChunkTargets),
    ProjectPositionStore: (IReadProjectPositions, IWriteProjectPositions),
    ConfigApplyStore: (),
    ConfigImportStore: (),
    InvitationStore: (),
    UrgencyStore: (IReadUrgencyRepository, IWriteUrgencyRepository),
    UrgencyOrderStore: (IReadUrgencyOrder, IWriteUrgencyOrder),
    TenantSettingsStore: (IReadTenantSettings, IWriteTenantSettings),
    UrgencyChunksStore: (IReadUrgencyChunks, IWriteUrgencyChunks),
    ConfigRevisionsStore: (),
    FindingStore: (IReadFindingRepository, IWriteFindingRepository),
    GraphStore: (IReadGraphRepository, IWriteGraphRepository, IReadGraphBodies, IReadNodeExecutors),
    TranscriptSegmentStore: (IReadTranscriptSegments, IWriteTranscriptSegments),
    TranscriptEventStore: (IReadTranscriptEvents, IWriteTranscriptEvents),
    AnalyticsEventQueryStore: (IReadAnalyticsEventQueries,),
    AnalyticsOperationalStore: (IReadOperationalAnalytics,),
    EnvTimelineStore: (IReadEnvTimelineFacts,),
    ForgeAnnotationStore: (IReadAnnotatedSources, IWriteAnnotatedSources),
    ProjectLabels: (IReadProjectLabels,),
}


#: Each field of the tenant's one chunk-store bundle, and the chunk ports that resolve to it.
CHUNK_PORTS: Mapping[str, tuple[type[Any], ...]] = {
    "facts": (IReadChunkFactsRepository,),
    "record": (IReadChunkRecordRepository, IWriteChunkRecordRepository),
    "lifecycle": (IReadChunkLifecycleRepository, IWriteChunkLifecycleRepository),
    "work_refs": (IReadChunkWorkRefsRepository, IWriteChunkWorkRefsRepository),
    "queue": (IReadChunkQueueRepository, IWriteChunkQueueRepository),
    "route": (IReadChunkRouteRepository, IWriteChunkRouteRepository),
    "movement": (IReadChunkMovementRepository, IWriteChunkMovementRepository),
    "artifacts": (IReadChunkArtifactsRepository, IWriteChunkArtifactsRepository),
    "questions": (IReadChunkQuestionsRepository, IWriteChunkQuestionsRepository),
    "decisions": (IReadChunkDecisionsRepository, IWriteChunkDecisionsRepository),
    "escalations": (IReadChunkEscalationsRepository, IWriteChunkEscalationsRepository),
    "events": (IReadChunkEventsRepository, IWriteChunkEventsRepository),
    "usage": (IReadChunkUsageRepository, IWriteChunkUsageRepository),
    "delivery": (IReadChunkDeliveryRepository, IWriteChunkDeliveryRepository),
    "hub_exec": (IReadChunkHubExecRepository, IWriteChunkHubExecRepository),
    "dependencies": (IReadChunkDependenciesRepository, IWriteChunkDependenciesRepository),
}


def port_identity_violations(tenant: Resolver) -> list[str]:
    """Each port, in the tenant scope ``tenant`` resolves through, that is not its adapter's instance."""
    problems: list[str] = []
    for adapter, ports in ADAPTER_PORTS.items():
        owned = tenant.get(adapter)
        problems.extend(
            f"{each.__qualname__} is not {adapter.__qualname__}'s instance"
            for each in ports
            if tenant.get(each) is not owned
        )
    chunks = tenant_chunk_stores(tenant)
    for field, ports in CHUNK_PORTS.items():
        problems.extend(
            f"{each.__qualname__} is not ChunkStores.{field}"
            for each in ports
            if tenant.get(each) is not getattr(chunks, field)
        )
    return problems


def process_identity_violations(process: Resolver) -> list[str]:
    """Each process port that is not the process container's instance of its adapter."""
    retained: tuple[tuple[str, object, Any], ...] = (
        ("IReadHubEventLog", process.get(IReadHubEventLog), HubEventLogStore),
        ("IWriteHubEventLog", process.get(IWriteHubEventLog), HubEventLogStore),
        ("IHubInvariantChecker", process.get(IHubInvariantChecker), HubInvariants),
        ("IReadTraceSteps", process.get(IReadTraceSteps), TraceStore),
        ("IReadTraceStatus", process.get(IReadTraceStatus), TraceStore),
        ("IWriteTraceCursor", process.get(IWriteTraceCursor), TraceStore),
        ("IReadEgress", process.get(IReadEgress), EgressStore),
        ("IWriteEgressCursor", process.get(IWriteEgressCursor), EgressStore),
        ("HubActions.catalogue", process.get(HubActions).catalogue, HubActionCatalogue),
    )
    return [f"{name} is not its container instance" for name, field, key in retained if field is not process.get(key)]


#: The process values every tenant scope resolves to the process scope's one instance.
PROCESS_SHARED: tuple[type[Any], ...] = (
    HubActions,
    HubActionCatalogue,
    IConfigCodec,
    PackagedGraphs,
    PackagedSystemArtifacts,
)


def process_sharing_violations(process: Resolver, tenant: Resolver) -> list[str]:
    """Each process value the tenant scope resolves to an instance other than the process scope's."""
    return [
        f"{key.__qualname__} is not the process instance"
        for key in PROCESS_SHARED
        if tenant.get(key) is not process.get(key)
    ]
