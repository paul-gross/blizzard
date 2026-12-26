"""The delivery area's registrations: the catalogue of the hub's actions the entrypoint supplies, each tenant's flow
executor — hub-node router, turn runner and turn publishers — and, once per process, the action loop as a resource
whose finalizer stops it, the action pass driver over it, and the step wake the domain names as ``IHubStepWake``.

Each executor class is registered under its own type, never the driver's protocol, so a tenant's turns and its
announced turns are two registrations. The store-free graph declares each key absent."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.platform_tracing.tracer import IPlatformTracer
from winter_fleet.foundation.registry.interface import Lifetime, Registry, port
from winter_fleet.hub.config import HubConfig
from winter_fleet.hub.delivery.action_loop import ActionLoop
from winter_fleet.hub.delivery.action_pass import ActionPassDriver
from winter_fleet.hub.delivery.action_registry import HubActions
from winter_fleet.hub.delivery.flow_changes import FlowAnnouncer
from winter_fleet.hub.delivery.flow_driver import StepWake
from winter_fleet.hub.delivery.flow_turn import ITurnPublisher, TurnRunner
from winter_fleet.hub.delivery.hub_node import HubNodeRouter
from winter_fleet.hub.domain.chunk.event_log import EventLogService
from winter_fleet.hub.domain.chunk.ports.artifacts import IWriteChunkArtifactsRepository
from winter_fleet.hub.domain.chunk.ports.decisions import IWriteChunkDecisionsRepository
from winter_fleet.hub.domain.chunk.ports.escalations import IWriteChunkEscalationsRepository
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.hub_exec import IWriteChunkHubExecRepository
from winter_fleet.hub.domain.chunk.ports.movement import IWriteChunkMovementRepository
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.config.forges import IReadForgeRepository
from winter_fleet.hub.domain.config.repositories import IReadRepositoryRecordRepository
from winter_fleet.hub.domain.delivery.node_defaults import LiveNodeDefaults
from winter_fleet.hub.domain.delivery.ports.flows import IFlowChangePublisher, IHubStepRefusals, IWriteFlows
from winter_fleet.hub.domain.execution.apply import IHubStepWake
from winter_fleet.hub.domain.execution.auth.shell import ShellAdmission
from winter_fleet.hub.domain.garden.delivery.service import GardenDeliveryRecorder
from winter_fleet.hub.domain.garden.review.service import ReviewFindingsRecorder
from winter_fleet.hub.domain.garden.run_context import IReadRunContextRepository
from winter_fleet.hub.domain.graph.actions import HubActionCatalogue
from winter_fleet.hub.domain.graph.model import IReadGraphRepository
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions
from winter_fleet.hub.domain.projects.links import IReadProjectLinks
from winter_fleet.hub.domain.projects.model import IReadProjectRepository
from winter_fleet.hub.domain.projects.targets import ChunkTargets
from winter_fleet.hub.events.broker import EventBroker
from winter_fleet.hub.forge.registry import ForgeRegistry
from winter_fleet.hub.settings.source import HubConfigSource
from winter_fleet.hub.tenancy import STORE_UNAVAILABLE, StoreScope
from winter_fleet.hub.work_sources.source import IWorkSourceRegistry

#: The tenant keys :func:`register` declares beyond the catalogue, for the store-free graph to declare absent.
_TENANT_KEYS: tuple[type[Any], ...] = (
    HubNodeRouter,
    IHubStepRefusals,
    TurnRunner,
    ITurnPublisher,
    IFlowChangePublisher,
    FlowAnnouncer,
)


#: The process keys :func:`register` declares beyond the catalogue, for the store-free graph to declare absent.
_PROCESS_KEYS: tuple[type[Any], ...] = (
    ActionLoop,
    ActionPassDriver,
    StepWake,
    IHubStepWake,
)


def register(registry: Registry) -> None:
    """Declare the catalogue that resolves to the borrowed actions' own, the action loop and the pass driver over it,
    and the step wake under its own type and the domain's."""
    registry.factory(action_catalogue, lifetime=Lifetime.PROCESS)
    registry.resource(action_loop, lifetime=Lifetime.PROCESS)
    registry.factory(action_pass_driver, lifetime=Lifetime.PROCESS)
    step_wake = registry.service(StepWake, lifetime=Lifetime.PROCESS)
    registry.alias(port(IHubStepWake), step_wake)


def register_absent(registry: Registry) -> None:
    """Declare the action loop, the pass driver and the step wake absent, for the store-free graph."""
    for missing in _PROCESS_KEYS:
        registry.absent(port(missing), lifetime=Lifetime.PROCESS, label=STORE_UNAVAILABLE)


def register_tenant(registry: Registry) -> None:
    """Declare the tenant's hub-node router and the refusals it answers, its turn runner, and the publishers a turn
    announces through, each once per tenant."""
    router = registry.factory(hub_node_router, lifetime=Lifetime.TENANT)
    registry.alias(port(IHubStepRefusals), router)
    registry.factory(turn_runner, lifetime=Lifetime.TENANT)
    registry.factory(turn_publisher, lifetime=Lifetime.TENANT)
    registry.factory(flow_change_publisher, lifetime=Lifetime.TENANT)
    registry.service(FlowAnnouncer, lifetime=Lifetime.TENANT)


def register_tenant_absent(registry: Registry) -> None:
    """Declare the tenant's flow executor absent, for the store-free graph."""
    for missing in _TENANT_KEYS:
        registry.absent(port(missing), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)


def action_loop() -> Iterator[ActionLoop]:
    """The one action loop every tenant's passes share, stopped when the process scope closes."""
    loop = ActionLoop()
    try:
        yield loop
    finally:
        loop.stop()


def action_pass_driver(loop: ActionLoop) -> ActionPassDriver:
    """Takes every tenant's action passes on the one loop, each let go the default grace past its bound."""
    return ActionPassDriver(loop)


def action_catalogue(actions: HubActions) -> HubActionCatalogue:
    """The actions' catalogue."""
    return actions.catalogue


def turn_publisher(events: EventBroker) -> ITurnPublisher:
    """What a turn announces its event rows and flow facts through: the tenant's broker."""
    return events


def flow_change_publisher(events: EventBroker) -> IFlowChangePublisher:
    """What a flow's change is announced through: the tenant's broker."""
    return events


def hub_node_router(
    artifacts: IWriteChunkArtifactsRepository,
    hub_exec: IWriteChunkHubExecRepository,
    escalations: IWriteChunkEscalationsRepository,
    record: IReadChunkRecordRepository,
    transactions: IHubTransactions,
    events: EventLogService,
    clock: IClock,
    repositories: IReadRepositoryRecordRepository,
    forge_records: IReadForgeRepository,
    links: IReadProjectLinks,
    targets: ChunkTargets,
    projects: IReadProjectRepository,
    work_sources: IWorkSourceRegistry,
    movement: IWriteChunkMovementRepository,
    decisions: IWriteChunkDecisionsRepository,
    graphs: IReadGraphRepository,
    facts: IReadChunkFactsRepository,
    shell: ShellAdmission,
    config: HubConfig,
    node_defaults: LiveNodeDefaults,
) -> HubNodeRouter:
    """The tenant's hub-node router, following the latest graph as the boot config says, its unauthored bounce caps
    the hub's live node defaults."""
    return HubNodeRouter(
        artifacts=artifacts,
        hub_exec=hub_exec,
        escalations=escalations,
        record=record,
        transactions=transactions,
        events=events,
        clock=clock,
        repositories=repositories,
        forge_records=forge_records,
        links=links,
        targets=targets,
        projects=projects,
        work_sources=work_sources,
        movement=movement,
        decisions=decisions,
        graphs=graphs,
        facts=facts,
        shell=shell,
        follow_latest_default=config.follow_latest,
        node_defaults=node_defaults,
    )


def turn_runner(
    flows: IWriteFlows,
    facts: IReadChunkFactsRepository,
    record: IReadChunkRecordRepository,
    graphs: IReadGraphRepository,
    artifacts: IWriteChunkArtifactsRepository,
    transactions: IHubTransactions,
    router: HubNodeRouter,
    events: EventLogService,
    publisher: ITurnPublisher,
    flow_announcer: FlowAnnouncer,
    clock: IClock,
    repositories: IReadRepositoryRecordRepository,
    forge_records: IReadForgeRepository,
    links: IReadProjectLinks,
    targets: ChunkTargets,
    projects: IReadProjectRepository,
    actions: HubActions,
    passes: ActionPassDriver,
    forges: ForgeRegistry,
    review_findings: ReviewFindingsRecorder,
    garden_delivery: GardenDeliveryRecorder,
    run_context: IReadRunContextRepository,
    work_sources: IWorkSourceRegistry,
    tracer: IPlatformTracer,
    config: HubConfig,
    config_source: HubConfigSource,
    node_defaults: LiveNodeDefaults,
    scope: StoreScope,
) -> TurnRunner:
    """The tenant's turn runner: each turn is bound to the config the settings graph resolves when it starts, and
    announces its public URL as the boot config names it."""
    return TurnRunner(
        flows=flows,
        facts=facts,
        record=record,
        graphs=graphs,
        artifacts=artifacts,
        transactions=transactions,
        router=router,
        events=events,
        publisher=publisher,
        flow_announcer=flow_announcer,
        clock=clock,
        repositories=repositories,
        forge_records=forge_records,
        links=links,
        targets=targets,
        projects=projects,
        actions=actions,
        passes=passes,
        forges=forges,
        review_findings=review_findings,
        garden_delivery=garden_delivery,
        run_context=run_context,
        tenant_id=scope.tenant,
        public_url=config.public_address,
        work_sources=work_sources,
        tracer=tracer,
        pass_config=config_source.resolved,
        node_defaults=node_defaults,
    )
