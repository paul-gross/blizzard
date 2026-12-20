"""The chunk area's registrations: each chunk concept's ports over the tenant's adapter for that concept, the ports
other areas answer for it, and its domain services.

Each concept's adapter is a ``Ref`` the root hands in; the concept's write port and read port both alias it, so both
keys resolve to one instance. The area names no adapter; the store-free graph declares each registration absent, from
the same roster."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from winter_fleet.foundation.registry.interface import Lifetime, Ref, Registry, port
from winter_fleet.foundation.roles import adapter_model
from winter_fleet.hub.domain.chunk.dependencies import DependencyService
from winter_fleet.hub.domain.chunk.event_log import EventLogService
from winter_fleet.hub.domain.chunk.ingest import IngestService, IWorkItemProjectRead
from winter_fleet.hub.domain.chunk.live_reads import LiveHolderReads, OpenEscalationReads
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
from winter_fleet.hub.domain.chunk.ports.runner_requeues import (
    IReadChunkRunnerRequeuesRepository,
    IWriteChunkRunnerRequeuesRepository,
)
from winter_fleet.hub.domain.chunk.ports.usage import IReadChunkUsageRepository, IWriteChunkUsageRepository
from winter_fleet.hub.domain.chunk.ports.work_refs import IReadChunkWorkRefsRepository, IWriteChunkWorkRefsRepository
from winter_fleet.hub.tenancy import STORE_UNAVAILABLE


@adapter_model
@dataclass(frozen=True)
class ChunkStoreTargets:
    """The ``Ref`` each chunk concept's ports alias onto: one adapter per concept, keyed by its write port, which also
    answers its read port."""

    facts: Ref[IReadChunkFactsRepository]
    record: Ref[IWriteChunkRecordRepository]
    lifecycle: Ref[IWriteChunkLifecycleRepository]
    work_refs: Ref[IWriteChunkWorkRefsRepository]
    queue: Ref[IWriteChunkQueueRepository]
    route: Ref[IWriteChunkRouteRepository]
    movement: Ref[IWriteChunkMovementRepository]
    artifacts: Ref[IWriteChunkArtifactsRepository]
    questions: Ref[IWriteChunkQuestionsRepository]
    decisions: Ref[IWriteChunkDecisionsRepository]
    escalations: Ref[IWriteChunkEscalationsRepository]
    events: Ref[IWriteChunkEventsRepository]
    usage: Ref[IWriteChunkUsageRepository]
    delivery: Ref[IWriteChunkDeliveryRepository]
    hub_exec: Ref[IWriteChunkHubExecRepository]
    dependencies: Ref[IWriteChunkDependenciesRepository]
    runner_requeues: Ref[IWriteChunkRunnerRequeuesRepository]


#: Each chunk concept's write port — the facts' read port — and the read port aliased beside it, by its target's name.
_CONCEPTS: tuple[tuple[str, type[Any], type[Any] | None], ...] = (
    ("facts", IReadChunkFactsRepository, None),
    ("record", IWriteChunkRecordRepository, IReadChunkRecordRepository),
    ("lifecycle", IWriteChunkLifecycleRepository, IReadChunkLifecycleRepository),
    ("work_refs", IWriteChunkWorkRefsRepository, IReadChunkWorkRefsRepository),
    ("queue", IWriteChunkQueueRepository, IReadChunkQueueRepository),
    ("route", IWriteChunkRouteRepository, IReadChunkRouteRepository),
    ("movement", IWriteChunkMovementRepository, IReadChunkMovementRepository),
    ("artifacts", IWriteChunkArtifactsRepository, IReadChunkArtifactsRepository),
    ("questions", IWriteChunkQuestionsRepository, IReadChunkQuestionsRepository),
    ("decisions", IWriteChunkDecisionsRepository, IReadChunkDecisionsRepository),
    ("escalations", IWriteChunkEscalationsRepository, IReadChunkEscalationsRepository),
    ("events", IWriteChunkEventsRepository, IReadChunkEventsRepository),
    ("usage", IWriteChunkUsageRepository, IReadChunkUsageRepository),
    ("delivery", IWriteChunkDeliveryRepository, IReadChunkDeliveryRepository),
    ("hub_exec", IWriteChunkHubExecRepository, IReadChunkHubExecRepository),
    ("dependencies", IWriteChunkDependenciesRepository, IReadChunkDependenciesRepository),
    ("runner_requeues", IWriteChunkRunnerRequeuesRepository, IReadChunkRunnerRequeuesRepository),
)


#: The area's services, each registered by class.
_SERVICES: tuple[type[Any], ...] = (
    EventLogService,
    IngestService,
    DependencyService,
    LiveHolderReads,
    OpenEscalationReads,
)


def register(
    registry: Registry,
    *,
    stores: ChunkStoreTargets,
    submissions: Ref[IReadChunkFlowSubmissions],
    work_items: Ref[IWorkItemProjectRead],
) -> None:
    """Declare each chunk concept's ports once per tenant over the concept's adapter handed in, the flow submissions
    and work-item reads over the adapters handed in, and the area's services."""
    for name, write, read in _CONCEPTS:
        target: Ref[Any] = getattr(stores, name)
        registry.alias(port(write), target)
        if read is not None:
            registry.alias(port(read), target)
    registry.alias(port(IReadChunkFlowSubmissions), submissions)
    registry.alias(port(IWorkItemProjectRead), work_items)
    for service in _SERVICES:
        registry.service(service, lifetime=Lifetime.TENANT)


#: Every tenant key :func:`register` declares, for the store-free graph to declare absent.
_TENANT_KEYS: tuple[type[Any], ...] = (
    IReadChunkFactsRepository,
    IWriteChunkRecordRepository,
    IWriteChunkLifecycleRepository,
    IWriteChunkWorkRefsRepository,
    IWriteChunkQueueRepository,
    IWriteChunkRouteRepository,
    IWriteChunkMovementRepository,
    IWriteChunkArtifactsRepository,
    IWriteChunkQuestionsRepository,
    IWriteChunkDecisionsRepository,
    IWriteChunkEscalationsRepository,
    IWriteChunkEventsRepository,
    IWriteChunkUsageRepository,
    IWriteChunkDeliveryRepository,
    IWriteChunkHubExecRepository,
    IWriteChunkDependenciesRepository,
    IWriteChunkRunnerRequeuesRepository,
    *(read for _, _, read in _CONCEPTS if read is not None),
    IReadChunkFlowSubmissions,
    IWorkItemProjectRead,
    *_SERVICES,
)


def register_absent(registry: Registry) -> None:
    """Declare the area's ports and services absent, for the store-free graph."""
    for missing in _TENANT_KEYS:
        registry.absent(port(missing), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)
