"""Every graph a blizzard process records: each hub shape, each host shape, ``tick``'s host of one, the host-free app's graph, and each graph a
command selects — hub client and local verbs, worker and daemon-client verbs, the stopped-host verbs, the store-file
verbs and ``dev check-invariants``' three.

One enumerator, so a guard that runs over every graph names no graph itself; each ``RecordedGraph`` records afresh, so a
planted case may add to what it returns."""

from __future__ import annotations

import inspect
import itertools
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any, cast

import click

from blizzard.cli import command_root
from blizzard.cli import wiring as cli_shared
from blizzard.foundation.clock import IClock, IMonotonicClock
from blizzard.foundation.platform_tracing.handle import IPlatformTracing
from blizzard.foundation.registry.interface import Lifetime, port
from blizzard.foundation.registry.internal.recording import Kind, RecordingRegistry
from blizzard.foundation.registry.internal.translation import (
    COMMAND_LIFETIMES,
    HOST_LIFETIMES,
    HUB_LIFETIMES,
    ProcessLifetimes,
)
from blizzard.foundation.registry.scopes import ScopeValue, ScopeValues, supply
from blizzard.hub import process_root
from blizzard.hub.cli import hub
from blizzard.hub.cli import invariants as hub_invariants
from blizzard.hub.cli import wiring as hub_client
from blizzard.hub.cli.command import HubCommand
from blizzard.hub.cli.local_command import LocalCommand, StoreMoveCommand
from blizzard.hub.cli.local_root import StoreBacked, event_log_graph
from blizzard.runner import edge_wiring
from blizzard.runner import wiring as runner_wiring
from blizzard.runner.cli import daemon_wiring, runner, runtime_wiring
from blizzard.runner.cli import local_root as runner_local_root
from blizzard.runner.cli.command_base import SelectedCommand
from blizzard.runner.cli.host_command_root import AREAS as HOST_COMMAND_AREAS
from blizzard.runner.cli.store_file_roots import INGEST_AREAS, RESET_AREAS
from blizzard.runner.config import RunnerConfig, SubscriptionDeclaration
from blizzard.runner.host_config import HostConfig
from blizzard.runner.host_root import host_free_registered, register_host_infrastructure
from blizzard.runner.hosting.ports import IHostRunnerHub
from blizzard.runner.hosting.reconcile import (
    HostRunnerRoster,
)
from blizzard.runner.hub.client import IHostRecordReader
from blizzard.runner.hub.host_options import HostHubOptions
from blizzard.runner.loop.host_tick import HostTickInForce
from blizzard.runner.runner_ingest import IngestOptions
from blizzard.runner.tracing.host_options import HostTracingOptions, LentPlatformTracing, LentReceivedTelemetry
from blizzard.runner.transfer.host_files import IHostStoreFiles
from blizzard.runner.usage.external_usage_sample import IAttemptLaneRoster


@dataclass(frozen=True)
class RecordedGraph:
    """One graph a process records: its name, how it is recorded, the lifetimes it builds on and the scope values it
    opens with (validation reads only their keys)."""

    name: str
    record: Callable[[], RecordingRegistry]
    lifetimes: ProcessLifetimes
    values: ScopeValues = field(default_factory=ScopeValues)


def _hub_shape(
    *, store_backed: bool, settings: bool, versions: bool, exports: bool, controlled: bool
) -> Callable[[], RecordingRegistry]:
    def record() -> RecordingRegistry:
        return process_root.registered(
            store_backed=store_backed,
            settings=settings,
            versions=versions,
            trace_export=exports,
            egress_export=exports,
            controlled_clock=controlled,
        )

    return record


#: Every hub graph shape the root registers, by name: whether it is store-backed, holds settings, a version window and
#: the trace and egress exports, and controls its clock.
HUB_SHAPE_SWITCHES: dict[str, tuple[bool, bool, bool, bool, bool]] = {
    "hub-store-backed": (True, True, True, False, False),
    "hub-store-backed-exporting": (True, True, True, True, False),
    "hub-store-backed-settings-less": (True, False, True, False, False),
    "hub-store-backed-windowless": (True, True, False, False, False),
    "hub-store-backed-controlled-clock": (True, True, True, False, True),
    "hub-store-free": (False, False, False, False, False),
    "hub-store-free-controlled-clock": (False, False, False, False, True),
}

HUB_SHAPES: tuple[RecordedGraph, ...] = tuple(
    RecordedGraph(
        name,
        _hub_shape(store_backed=backed, settings=settings, versions=versions, exports=exports, controlled=controlled),
        HUB_LIFETIMES,
    )
    for name, (backed, settings, versions, exports, controlled) in HUB_SHAPE_SWITCHES.items()
)

#: The context values the host infrastructure opens with.
HOST_VALUES = ScopeValues(
    (
        supply(port(RunnerConfig), object()),
        supply(port(HostConfig), object()),
        supply(port(IClock), object()),
        supply(port(IMonotonicClock), object()),
        supply(port(runner_wiring.HostRuntimeOptions), object()),
        supply(port(HostHubOptions), object()),
        supply(port(HostTracingOptions), object()),
        supply(port(LentPlatformTracing), object()),
        supply(port(LentReceivedTelemetry), object()),
        supply(port(HostTickInForce[SubscriptionDeclaration]), object()),
        supply(port(IAttemptLaneRoster), object()),
        supply(port(HostRunnerRoster), object()),
    )
)


def host_graph(
    *,
    registered: bool = False,
    settings_in_force: bool = False,
    store_hosts: bool = False,
    records_reconcile: bool = False,
) -> RecordingRegistry:
    """The production host graph in one shape, recorded in a registry a planted case can add to."""
    registry = RecordingRegistry()
    runner_wiring.register_infrastructure_contexts(registry)
    register_host_infrastructure(
        registry,
        registered=registered,
        settings_in_force=settings_in_force,
        store_hosts=store_hosts,
        records_reconcile=records_reconcile,
    )
    return registry


def _host_shape(**shape: bool) -> Callable[[], RecordingRegistry]:
    return lambda: host_graph(**shape)


#: Every host graph shape: a host token or none, settings in force or not, store-hosted runners or not.
HOST_SHAPES: tuple[RecordedGraph, ...] = tuple(
    RecordedGraph(
        f"host-{'registered' if registered else 'unregistered'}"
        f"-{'settings' if settings_in_force else 'settings-less'}-{'store-hosts' if store_hosts else 'file-hosts'}",
        _host_shape(registered=registered, settings_in_force=settings_in_force, store_hosts=store_hosts),
        HOST_LIFETIMES,
        HOST_VALUES,
    )
    for registered in (False, True)
    for settings_in_force in (False, True)
    for store_hosts in (False, True)
)

#: ``tick``'s host of one, holding the host's token or not: no settings in force, no store-hosted runners, beside the
#: reconcile of its records.
HOSTS_OF_ONE: tuple[RecordedGraph, ...] = tuple(
    RecordedGraph(
        f"tick-{'registered' if registered else 'unregistered'}",
        _host_shape(registered=registered, records_reconcile=True),
        HOST_LIFETIMES,
        HOST_VALUES,
    )
    for registered in (False, True)
)


def _process_contexts(record: Callable[[], RecordingRegistry]) -> ScopeValues:
    """A placeholder for each process-lifetime context ``record`` declares: what its opener hands it."""
    return ScopeValues(
        tuple(
            supply(port(cast("type[object]", entry.key)), object())
            for entry in record().entries
            if entry.kind is Kind.CONTEXT and entry.lifetime is Lifetime.PROCESS
        )
    )


def _host_free(stored: bool) -> Callable[[], RecordingRegistry]:
    return lambda: host_free_registered(stored=stored)


#: The graph an app built without a host root serves from, handed an engine or not.
HOST_FREE_GRAPHS: tuple[RecordedGraph, ...] = tuple(
    RecordedGraph(
        "host-free-stored" if stored else "host-free-store-free",
        _host_free(stored),
        HOST_LIFETIMES,
        _process_contexts(_host_free(stored)),
    )
    for stored in (False, True)
)

#: The context values the stopped-host command root opens with.
HOST_COMMAND_VALUES: tuple[ScopeValue[Any], ...] = (
    supply(port(RunnerConfig), object()),
    supply(port(HostConfig), object()),
    supply(port(IClock), object()),
    supply(port(runner_wiring.HostRuntimeOptions), object()),
    supply(port(IPlatformTracing), object()),
)

#: The stopped-host verbs' command root, bare and beside the runner service ``add`` and ``retire`` pass it.
HOST_COMMAND_GRAPHS: tuple[RecordedGraph, ...] = (
    RecordedGraph(
        "host-command-root",
        lambda: command_root.registered(HOST_COMMAND_AREAS),
        HOST_LIFETIMES,
        ScopeValues(HOST_COMMAND_VALUES),
    ),
    RecordedGraph(
        "host-command-add-retire",
        lambda: command_root.registered((*HOST_COMMAND_AREAS, runner_wiring.register_stopped_host_runner_service)),
        HOST_LIFETIMES,
        ScopeValues((*HOST_COMMAND_VALUES, supply(port(IHostRunnerHub), object()))),
    ),
)

#: The verbs moving whole store files: ``store reset`` and ``ingest``.
STORE_FILE_GRAPHS: tuple[RecordedGraph, ...] = (
    RecordedGraph(
        "store-reset",
        lambda: command_root.registered(RESET_AREAS),
        COMMAND_LIFETIMES,
        ScopeValues((supply(runtime_wiring.CARRIER, object()), supply(port(IClock), object()))),
    ),
    RecordedGraph(
        "ingest",
        lambda: command_root.registered(INGEST_AREAS),
        COMMAND_LIFETIMES,
        ScopeValues(
            (
                supply(port(HostConfig), object()),
                supply(port(IHostRecordReader), object()),
                supply(port(IngestOptions), object()),
                supply(port(IHostStoreFiles), object()),
                supply(port(IClock), object()),
            )
        ),
    ),
)


def walk(group: click.Group, path: tuple[str, ...] = ()) -> Iterator[tuple[tuple[str, ...], click.Command]]:
    """Each leaf command under ``group``, by its path."""
    context = click.Context(group)
    for name in group.list_commands(context):
        command = group.get_command(context, name)
        assert command is not None, (*path, name)
        if isinstance(command, click.Group):
            yield from walk(command, (*path, command.name or name))
        else:
            yield (*path, command.name or name), command


def worker_commands() -> list[tuple[tuple[str, ...], SelectedCommand]]:
    """Each container-wired ``runner`` verb, worker and daemon client, by its path."""
    return [(path, command) for path, command in walk(runner) if isinstance(command, SelectedCommand)]


def hub_client_verbs() -> list[tuple[str, HubCommand]]:
    """Each ``hub`` verb that opens a ``COMMAND`` container, by its path."""
    return [(" ".join(path), command) for path, command in walk(hub) if isinstance(command, HubCommand)]


def _areas_graph(areas: Sequence[command_root.Area]) -> Callable[[], RecordingRegistry]:
    return lambda: command_root.registered(areas)


def _local_graph(command: click.Command) -> Callable[[], RecordingRegistry]:
    def record() -> RecordingRegistry:
        if isinstance(command, StoreMoveCommand):
            graph, areas = event_log_graph()[0], ()
        else:
            assert isinstance(command, LocalCommand)
            graph, areas = command.graph(), command.areas()
        registry = process_root.registered(store_backed=True) if isinstance(graph, StoreBacked) else RecordingRegistry()
        for area in areas:
            area(registry)
        return registry

    return record


def hub_local_graphs() -> list[RecordedGraph]:
    """Each local ``hub`` verb's selected graph; ``init`` and ``migrate`` select the one the event log opener
    declares."""
    return [
        RecordedGraph(f"hub {' '.join(path)}", _local_graph(command), HUB_LIFETIMES)
        for path, command in walk(hub)
        if isinstance(command, (LocalCommand, StoreMoveCommand))
    ]


#: The areas ``dev check-invariants`` composes when both daemons are named.
DEV_CLIENT_AREAS: tuple[command_root.Area, ...] = (cli_shared.register, hub_client.register, daemon_wiring.register)

#: ``dev check-invariants``' graphs: the client's ``COMMAND`` areas, the hub half's and the runner local root's.
DEV_GRAPHS: tuple[RecordedGraph, ...] = (
    RecordedGraph("dev-client", _areas_graph(DEV_CLIENT_AREAS), COMMAND_LIFETIMES),
    RecordedGraph("dev-offline-hub", _areas_graph((hub_invariants.invariant_area,)), HUB_LIFETIMES),
    RecordedGraph("dev-offline-runner", _areas_graph(runner_local_root.AREAS), HOST_LIFETIMES),
)


def command_graphs() -> list[RecordedGraph]:
    """Every graph a CLI verb selects, one per distinct area tuple for the client verbs."""
    graphs: list[RecordedGraph] = []
    seen: set[tuple[command_root.Area, ...]] = set()
    for path, command in hub_client_verbs():
        areas = tuple(command.areas())
        if areas not in seen:
            seen.add(areas)
            graphs.append(RecordedGraph(f"hub {path}", _areas_graph(areas), COMMAND_LIFETIMES))
    graphs.extend(hub_local_graphs())
    for path, command in worker_commands():
        graphs.append(
            RecordedGraph(f"runner {' '.join(path)}", _areas_graph(tuple(command.areas())), COMMAND_LIFETIMES)
        )
    graphs.extend(HOST_COMMAND_GRAPHS)
    graphs.extend(STORE_FILE_GRAPHS)
    graphs.extend(DEV_GRAPHS)
    return graphs


def every_recorded_graph() -> list[RecordedGraph]:
    """Every graph a blizzard process records."""
    return [*HUB_SHAPES, *HOST_SHAPES, *HOSTS_OF_ONE, *HOST_FREE_GRAPHS, *command_graphs()]


def edge_registrar_graph() -> RecordingRegistry:
    """Everything the runner's edge registrar declares: each of its registration functions, in every shape."""
    registry = RecordingRegistry()
    for name, register in inspect.getmembers(edge_wiring, inspect.isfunction):
        if not name.startswith("register_") or register.__module__ != edge_wiring.__name__:
            continue
        shapes = [parameter for parameter in inspect.signature(register).parameters if parameter != "registry"]
        for shape in itertools.product((False, True), repeat=len(shapes)):
            register(registry, **dict(zip(shapes, shape, strict=True)))
    return registry
