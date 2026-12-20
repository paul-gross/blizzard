"""The chunk-seam adapters over one connection seam and clock, as one record a test reads and seeds through."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, fields
from typing import Any, get_type_hints

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.registry.scopes import Resolver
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
from winter_fleet.hub.store.internal.chunk_usage_store import ChunkUsageStore
from winter_fleet.hub.store.internal.chunk_work_refs_store import ChunkWorkRefsStore
from winter_fleet.hub.store.scoped import ScopedConnections


@dataclass(frozen=True)
class ChunkStores:
    """One tenant's chunk-seam adapters, by chunk concept."""

    facts: ChunkFactsStore
    record: ChunkRecordStore
    lifecycle: ChunkLifecycleStore
    work_refs: ChunkWorkRefsStore
    queue: ChunkQueueStore
    route: ChunkRouteStore
    movement: ChunkMovementStore
    artifacts: ChunkArtifactsStore
    questions: ChunkQuestionsStore
    decisions: ChunkDecisionsStore
    escalations: ChunkEscalationsStore
    events: ChunkEventsStore
    usage: ChunkUsageStore
    delivery: ChunkDeliveryStore
    hub_exec: ChunkHubExecStore
    dependencies: ChunkDependenciesStore
    runner_requeues: ChunkRunnerRequeuesStore


def build_chunk_stores(store: ScopedConnections, clock: IClock) -> ChunkStores:
    """All chunk-seam adapters over one connection seam and clock."""
    return ChunkStores(
        facts=ChunkFactsStore(store, clock),
        record=ChunkRecordStore(store, clock),
        lifecycle=ChunkLifecycleStore(store),
        work_refs=ChunkWorkRefsStore(store, clock),
        queue=ChunkQueueStore(store, clock),
        route=ChunkRouteStore(store, clock),
        movement=ChunkMovementStore(store, clock),
        artifacts=ChunkArtifactsStore(store, clock),
        questions=ChunkQuestionsStore(store, clock),
        decisions=ChunkDecisionsStore(store, clock),
        escalations=ChunkEscalationsStore(store, clock),
        events=ChunkEventsStore(store, clock),
        usage=ChunkUsageStore(store, clock),
        delivery=ChunkDeliveryStore(store),
        hub_exec=ChunkHubExecStore(store, clock),
        dependencies=ChunkDependenciesStore(store, clock),
        runner_requeues=ChunkRunnerRequeuesStore(store),
    )


def tenant_chunk_stores(tenant: Resolver) -> ChunkStores:
    """The chunk-seam adapters ``tenant``'s scope registers, each resolved by its class."""
    return resolved_chunk_stores(tenant.get)


def resolved_chunk_stores(resolve: Callable[[type[Any]], Any]) -> ChunkStores:
    """The chunk-seam adapters ``resolve`` hands back, each asked for by its class."""
    hints = get_type_hints(ChunkStores)
    return ChunkStores(**{field.name: resolve(hints[field.name]) for field in fields(ChunkStores)})
