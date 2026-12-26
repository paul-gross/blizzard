"""The execution area's registrations: the detach path, the fleet and host-retirement services, the host's own fact
lane, the served-project reads a runner's declaration resolves against, the version window a registration is judged by,
and the chunk execution services — claim, apply, decision, requeue, release, question and fact ingest.

The services resolve the runners area's ports and the chunk reads by key; the area names no adapter. The version window
is a process value a root supplies, aliased onto the port the fleet judges through; a root without one declares it
absent. The store-free graph declares each registration absent, from the same roster."""

from __future__ import annotations

from typing import Any

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.registry.interface import Lifetime, Ref, Registry, port
from winter_fleet.hub.domain.accountability.ports import IWriteActRepository
from winter_fleet.hub.domain.chunk.event_log import EventLogService
from winter_fleet.hub.domain.chunk.model import WorkRefLabel
from winter_fleet.hub.domain.chunk.ports.artifacts import IReadChunkArtifactsRepository
from winter_fleet.hub.domain.chunk.ports.decisions import IWriteChunkDecisionsRepository
from winter_fleet.hub.domain.chunk.ports.escalations import IWriteChunkEscalationsRepository
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.movement import IWriteChunkMovementRepository
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.chunk.ports.route import IReadChunkRouteRepository, IWriteChunkRouteRepository
from winter_fleet.hub.domain.chunk.ports.work_sources import IWorkClosers
from winter_fleet.hub.domain.execution.apply import ApplyService, IHubStepWake
from winter_fleet.hub.domain.execution.auth.shell import ShellAdmission
from winter_fleet.hub.domain.execution.check_plan import CheckPlans
from winter_fleet.hub.domain.execution.claim import ClaimService
from winter_fleet.hub.domain.execution.decisions import DecisionService, RequeueService
from winter_fleet.hub.domain.execution.detach import DetachService
from winter_fleet.hub.domain.execution.facts import FactIngestService
from winter_fleet.hub.domain.execution.fleet import FleetService
from winter_fleet.hub.domain.execution.host_facts import HostFactIngestService
from winter_fleet.hub.domain.execution.host_retirement import HostRetirementService
from winter_fleet.hub.domain.execution.questions import QuestionService
from winter_fleet.hub.domain.execution.release import ReleaseService
from winter_fleet.hub.domain.graph.model import IReadGraphRepository
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions
from winter_fleet.hub.domain.projects.bulk_resolve import BulkProjectResolver
from winter_fleet.hub.domain.runners.host import IReadHostRegistry
from winter_fleet.hub.domain.runners.marks import ReportedMarks
from winter_fleet.hub.domain.runners.registration import IWriteRunnerRegistry, LiveOfflineCutoff, RetiredRunnerGuard
from winter_fleet.hub.domain.runners.served import IServedProjects
from winter_fleet.hub.domain.runners.version import IVersionWindow
from winter_fleet.hub.tenancy import STORE_UNAVAILABLE


def served_projects(resolver: BulkProjectResolver) -> IServedProjects:
    """The tenant's projects as a served declaration resolves against them, in one read per add or registration."""
    return resolver


def fleet_service(
    registry: IWriteRunnerRegistry,
    hosts: IReadHostRegistry,
    transactions: IHubTransactions,
    routes: IReadChunkRouteRepository,
    records: IReadChunkRecordRepository,
    facts: IReadChunkFactsRepository,
    detach: DetachService,
    retired: RetiredRunnerGuard,
    served: IServedProjects,
    versions: IVersionWindow,
    marks: ReportedMarks,
    clock: IClock,
    cutoff: LiveOfflineCutoff,
) -> FleetService:
    """The tenant's fleet service, its liveness judged against the hub's live offline cutoff."""
    return FleetService(
        registry=registry,
        hosts=hosts,
        transactions=transactions,
        routes=routes,
        records=records,
        facts=facts,
        detach=detach,
        retired=retired,
        served_projects=served,
        versions=versions,
        marks=marks,
        clock=clock,
        cutoff=cutoff,
    )


def apply_service(
    shell: ShellAdmission,
    facts: IReadChunkFactsRepository,
    records: IReadChunkRecordRepository,
    movement: IWriteChunkMovementRepository,
    decisions: IWriteChunkDecisionsRepository,
    escalations: IWriteChunkEscalationsRepository,
    transactions: IHubTransactions,
    route: IReadChunkRouteRepository,
    artifacts: IReadChunkArtifactsRepository,
    retired: RetiredRunnerGuard,
    clock: IClock,
    hub_step_wake: IHubStepWake,
    label: WorkRefLabel,
    closers: IWorkClosers,
    events: EventLogService,
) -> ApplyService:
    """The tenant's completion apply, its source closers judged against the tenant's configured work sources."""
    return ApplyService(
        shell=shell,
        facts=facts,
        records=records,
        movement=movement,
        decisions=decisions,
        escalations=escalations,
        transactions=transactions,
        route=route,
        artifacts=artifacts,
        retired=retired,
        clock=clock,
        hub_step_wake=hub_step_wake,
        label=label,
        closer_available=lambda source: closers.closer(source) is not None,
        events=events,
    )


def decision_service(
    facts: IReadChunkFactsRepository,
    route: IWriteChunkRouteRepository,
    decisions: IWriteChunkDecisionsRepository,
    transactions: IHubTransactions,
    retired: RetiredRunnerGuard,
    clock: IClock,
    closers: IWorkClosers,
    acts: IWriteActRepository,
    events: EventLogService,
) -> DecisionService:
    """The tenant's decision service, its source closers judged against the tenant's configured work sources."""
    return DecisionService(
        facts=facts,
        route=route,
        decisions=decisions,
        transactions=transactions,
        retired=retired,
        clock=clock,
        closer_available=lambda source: closers.closer(source) is not None,
        acts=acts,
        events=events,
    )


def requeue_service(
    movement: IWriteChunkMovementRepository,
    route: IWriteChunkRouteRepository,
    facts: IReadChunkFactsRepository,
    decisions: IWriteChunkDecisionsRepository,
    record: IReadChunkRecordRepository,
    graphs: IReadGraphRepository,
    transactions: IHubTransactions,
    clock: IClock,
    closers: IWorkClosers,
    acts: IWriteActRepository,
    events: EventLogService,
) -> RequeueService:
    """The tenant's requeue, its source closers judged against the tenant's configured work sources."""
    return RequeueService(
        movement=movement,
        route=route,
        facts=facts,
        decisions=decisions,
        record=record,
        graphs=graphs,
        transactions=transactions,
        clock=clock,
        closer_available=lambda source: closers.closer(source) is not None,
        acts=acts,
        events=events,
    )


def register(registry: Registry, *, versions: Ref[IVersionWindow] | None) -> None:
    """Declare the fleet services once per tenant, and the version window's port over the window handed in — absent
    when the root supplies none."""
    registry.factory(served_projects, lifetime=Lifetime.TENANT)
    registry.service(DetachService, lifetime=Lifetime.TENANT)
    registry.factory(fleet_service, lifetime=Lifetime.TENANT)
    registry.service(HostRetirementService, lifetime=Lifetime.TENANT)
    registry.service(HostFactIngestService, lifetime=Lifetime.TENANT)
    registry.service(ClaimService, lifetime=Lifetime.TENANT)
    registry.service(ShellAdmission, lifetime=Lifetime.TENANT)
    registry.service(CheckPlans, lifetime=Lifetime.TENANT)
    registry.factory(apply_service, lifetime=Lifetime.TENANT)
    registry.factory(decision_service, lifetime=Lifetime.TENANT)
    registry.factory(requeue_service, lifetime=Lifetime.TENANT)
    registry.service(ReleaseService, lifetime=Lifetime.TENANT)
    registry.service(QuestionService, lifetime=Lifetime.TENANT)
    registry.service(FactIngestService, lifetime=Lifetime.TENANT)
    if versions is None:
        registry.absent(port(IVersionWindow), lifetime=Lifetime.PROCESS, label=STORE_UNAVAILABLE)
    else:
        registry.alias(port(IVersionWindow), versions)


#: Every tenant key :func:`register` declares, for the store-free graph to declare absent.
_TENANT_KEYS: tuple[type[Any], ...] = (
    IServedProjects,
    DetachService,
    FleetService,
    HostRetirementService,
    HostFactIngestService,
    ClaimService,
    CheckPlans,
    ShellAdmission,
    ApplyService,
    DecisionService,
    RequeueService,
    ReleaseService,
    QuestionService,
    FactIngestService,
)


def register_absent(registry: Registry) -> None:
    """Declare the area's services and the version window's port absent, for the store-free graph."""
    for missing in _TENANT_KEYS:
        registry.absent(port(missing), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)
    registry.absent(port(IVersionWindow), lifetime=Lifetime.PROCESS, label=STORE_UNAVAILABLE)
