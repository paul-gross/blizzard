"""The API edge's registrations: the tenant's loaders, read services and view assemblers the routes render from, and
the process values — the hub's version window, a runner-serving root's supply, a controlled clock's controls — the
edge is served with.

The store-free graph declares the tenant services absent, a root that supplies no window declares the window absent, and
a process whose clock is not controlled holds no clock controls."""

from __future__ import annotations

from typing import Any, cast

from winter_fleet.foundation.clock import ControlledClock
from winter_fleet.foundation.registry.interface import Lifetime, Ref, Registry, port
from winter_fleet.hub.api.auth import MachineCredentials, TenantHostRegistries, TenantRunnerRegistries
from winter_fleet.hub.api.chunk_audience import ChunkAudience, whole_tenant
from winter_fleet.hub.api.chunk_detail import ChunkDetailLoader
from winter_fleet.hub.api.chunk_events import AnnouncedTurns, announce_minted
from winter_fleet.hub.api.chunk_frames import ChunkFrameLoader
from winter_fleet.hub.api.chunk_views import ChunkViewAssembler
from winter_fleet.hub.api.clock import ClockControlLock, ClockControls, clock_control_lock, clock_controls
from winter_fleet.hub.api.flow_places import FlowLineReads
from winter_fleet.hub.api.garden_formats import GardenFormats
from winter_fleet.hub.api.queue import QueueViewAssembler
from winter_fleet.hub.api.runners import RunnerReads
from winter_fleet.hub.api.subscriptions import SubscriptionLoader
from winter_fleet.hub.api.version_window import HubVersionWindow
from winter_fleet.hub.delivery.flow_turn import TurnRunner
from winter_fleet.hub.domain.cadence.sweep import MintAnnouncement
from winter_fleet.hub.domain.garden.proposals.closure import DefaultGraphEnsurer
from winter_fleet.hub.domain.graph.authoring import DefaultGraphService
from winter_fleet.hub.events.broker import EventBroker
from winter_fleet.hub.graphs import PackagedDefaultGraph, packaged_default_graph
from winter_fleet.hub.tenancy import STORE_UNAVAILABLE

#: The tenant services the edge registers by class.
_TENANT_SERVICES: tuple[type[Any], ...] = (
    ChunkFrameLoader,
    FlowLineReads,
    ChunkViewAssembler,
    ChunkDetailLoader,
    QueueViewAssembler,
    RunnerReads,
    SubscriptionLoader,
)

#: Every tenant key the edge declares, for the store-free graph to declare absent.
_TENANT_KEYS: tuple[type[Any], ...] = (*_TENANT_SERVICES, ChunkAudience, AnnouncedTurns)


def default_graph_ensurer(default_graph: DefaultGraphService, packaged: PackagedDefaultGraph) -> DefaultGraphEnsurer:
    """Ensures the tenant's default graph, minted from the packaged one when none has ever existed."""
    return lambda: default_graph.ensure_default(packaged.doc, definition_yaml=packaged.yaml)


def mint_announcement(frames: ChunkFrameLoader, events: EventBroker) -> MintAnnouncement:
    """Publishes a committed cadence mint's frames through the tenant's chunk-frame loader, and the queue's change."""
    return lambda minted: announce_minted(frames, events, minted)


def announced_turns(frames: ChunkFrameLoader, turns: TurnRunner) -> AnnouncedTurns:
    """The tenant's turns, each announcing the chunk frames of the move it routed."""
    return AnnouncedTurns(frames=frames, turns=turns)


def register(registry: Registry) -> Ref[GardenFormats]:
    """Declare the tenant's chunk-frame loader, the edge's view services and announced turns, once per tenant, the
    default graph a garden closure mints against, the announcement a cadence mint publishes, and the packaged default
    graph and the garden artifact formats once per process, handing back the formats' ``Ref``, which the garden area's
    port aliases."""
    for service in _TENANT_SERVICES:
        registry.service(service, lifetime=Lifetime.TENANT)
    registry.factory(whole_tenant, lifetime=Lifetime.TENANT)
    registry.factory(announced_turns, lifetime=Lifetime.TENANT)
    registry.factory(default_graph_ensurer, lifetime=Lifetime.TENANT)
    registry.factory(mint_announcement, lifetime=Lifetime.TENANT)
    registry.factory(packaged_default_graph, lifetime=Lifetime.PROCESS)
    return registry.service(GardenFormats, lifetime=Lifetime.PROCESS)


def register_absent(registry: Registry) -> None:
    """Declare the tenant services absent, for the store-free graph."""
    for missing in _TENANT_KEYS:
        registry.absent(port(missing), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)
    registry.absent(port(cast("type[Any]", MintAnnouncement)), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)
    registry.absent(port(PackagedDefaultGraph), lifetime=Lifetime.PROCESS, label=STORE_UNAVAILABLE)
    registry.absent(port(GardenFormats), lifetime=Lifetime.PROCESS, label=STORE_UNAVAILABLE)


def register_version_window(registry: Registry) -> Ref[HubVersionWindow]:
    """Declare the hub's version window as the process value the root supplies, handing back its ``Ref``."""
    return registry.context(port(HubVersionWindow), lifetime=Lifetime.PROCESS)


def register_version_window_absent(registry: Registry) -> None:
    """Declare the hub's version window absent, for a root that supplies none."""
    registry.absent(port(HubVersionWindow), lifetime=Lifetime.PROCESS, label=STORE_UNAVAILABLE)


def register_machine_credentials(registry: Registry) -> None:
    """Declare the credential capability and typed tenant accessors bound by the process root."""
    registry.service(TenantRunnerRegistries, lifetime=Lifetime.PROCESS)
    registry.service(TenantHostRegistries, lifetime=Lifetime.PROCESS)
    registry.service(MachineCredentials, lifetime=Lifetime.PROCESS)


def register_clock_controls(registry: Registry, *, controlled: bool) -> None:
    """Declare the clock-control lock and the controlled clock's routes once per process, over the controlled clock the
    root supplies, when ``controlled`` is set; each ``T | None`` is ``None`` otherwise."""
    if controlled:
        registry.context(port(ControlledClock), lifetime=Lifetime.PROCESS)
        lock = registry.factory(clock_control_lock, lifetime=Lifetime.PROCESS)
        controls = registry.factory(clock_controls, lifetime=Lifetime.PROCESS)
        registry.optional(port(ClockControlLock), lock, lifetime=Lifetime.PROCESS)
        registry.optional(port(ClockControls), controls, lifetime=Lifetime.PROCESS)
        return
    for missing in (ClockControlLock, ClockControls):
        registry.optional(port(missing), None, lifetime=Lifetime.PROCESS)
