"""Each graph a stopped-host verb selects validates on the host's lifetimes and keeps every registration rule: the
command root's bare graph (``token set``, the record verbs, ``prompt clear`` and ``install``), the root beside the
runner service ``add`` and ``retire`` pass it, and ``tick``'s host of one. Each guard rejects a planted fault: a second
owner, a ``COMMAND``-lifetime registration, a missing dependency."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest

from blizzard.cli import command_root
from blizzard.foundation.clock import IClock, IMonotonicClock
from blizzard.foundation.platform_tracing.handle import IPlatformTracing
from blizzard.foundation.registry.interface import Lifetime, port
from blizzard.foundation.registry.internal.recording import OWNING, Kind, RecordingRegistry
from blizzard.foundation.registry.internal.translation import HOST_LIFETIMES
from blizzard.foundation.registry.scopes import ScopeValue, ScopeValues, supply
from blizzard.runner import wiring as runner_wiring
from blizzard.runner.cli.host_command_root import AREAS
from blizzard.runner.composition import HostRunnerRoster
from blizzard.runner.config import RunnerConfig, SubscriptionDeclaration
from blizzard.runner.host_config import HostConfig
from blizzard.runner.host_file_runners import HostedEntries, HostFileRunners
from blizzard.runner.host_record_seed import HostRecordReads, HostRecordSeed
from blizzard.runner.host_records.service import HostRecordServices
from blizzard.runner.host_records_live import HostRecordsReconcile
from blizzard.runner.host_root import register_host_infrastructure
from blizzard.runner.host_seeding import HostedRunnerSeeder
from blizzard.runner.host_settings_reader import HostSettingsReader
from blizzard.runner.hosting.ports import IHostRunnerHub
from blizzard.runner.hosting.roster import IReadHostRoster
from blizzard.runner.hosting.service import HostedRunnerService
from blizzard.runner.hub.host_options import HostHubOptions
from blizzard.runner.hub.sealed_tokens import HubTokens
from blizzard.runner.loop.host_tick import HostTickInForce
from blizzard.runner.process.child_env import ToolProfileHolder
from blizzard.runner.store.runner_bound import RunnerSettingsAdapters, SettingsSeedClock
from blizzard.runner.tracing.host_options import HostTracingOptions
from blizzard.runner.usage.external_usage_sample import IAttemptLaneRoster
from tests.support.container_guards import (
    alias_identity_violations,
    default_factory_violations,
    duplicate_owners,
    graph_builds,
    legacy_registrations,
    lifetime_violations,
    role_key_violations,
    typed_accessor_violations,
)

#: The context values the command root opens with; validation reads only their keys.
_ROOT_VALUES: tuple[ScopeValue[Any], ...] = (
    supply(port(RunnerConfig), object()),
    supply(port(HostConfig), object()),
    supply(port(IClock), object()),
    supply(port(runner_wiring.HostRuntimeOptions), object()),
    supply(port(IPlatformTracing), object()),
)

#: What the command root composes for every verb that opens it.
_COMPOSED: tuple[object, ...] = (
    HostSettingsReader,
    HostRecordServices,
    HostRecordReads,
    HostRecordSeed,
    HubTokens,
    RunnerSettingsAdapters,
    SettingsSeedClock,
    HostedRunnerSeeder,
    IReadHostRoster,
)


def _host_of_one(registered: bool) -> Callable[[], RecordingRegistry]:
    """``tick``'s host of one, holding the host's token when ``registered``: the host's infrastructure with no settings
    in force and no store-hosted runners, beside the reconcile of its records."""

    def graph() -> RecordingRegistry:
        registry = RecordingRegistry()
        runner_wiring.register_infrastructure_contexts(registry)
        register_host_infrastructure(
            registry, registered=registered, settings_in_force=False, store_hosts=False, records_reconcile=True
        )
        return registry

    return graph


@dataclass(frozen=True)
class _Selected:
    """One graph a stopped-host verb selects: how it is recorded, the values it opens with, and what it composes."""

    name: str
    graph: Callable[[], RecordingRegistry]
    values: ScopeValues
    composed: tuple[object, ...]


_TICK_VALUES = ScopeValues(
    (
        supply(port(RunnerConfig), object()),
        supply(port(HostConfig), object()),
        supply(port(IClock), object()),
        supply(port(IMonotonicClock), object()),
        supply(port(runner_wiring.HostRuntimeOptions), object()),
        supply(port(HostHubOptions), object()),
        supply(port(HostTracingOptions), object()),
        supply(port(HostTickInForce[SubscriptionDeclaration]), object()),
        supply(port(IAttemptLaneRoster), object()),
        supply(port(HostRunnerRoster), object()),
    )
)

#: What ``tick`` resolves from its host of one before its runner's child opens.
_TICK_COMPOSED: tuple[object, ...] = (
    IReadHostRoster,
    HostRecordSeed,
    HostRecordReads,
    HostFileRunners,
    HostedEntries,
    HostedRunnerSeeder,
    ToolProfileHolder,
    HostRecordsReconcile,
)

_GRAPHS = [
    _Selected("root", lambda: command_root.registered(AREAS), ScopeValues(_ROOT_VALUES), _COMPOSED),
    _Selected(
        "add-retire",
        lambda: command_root.registered((*AREAS, runner_wiring.register_stopped_host_runner_service)),
        ScopeValues((*_ROOT_VALUES, supply(port(IHostRunnerHub), object()))),
        (*_COMPOSED, HostedRunnerService),
    ),
    _Selected("tick-unregistered", _host_of_one(registered=False), _TICK_VALUES, _TICK_COMPOSED),
    _Selected("tick-registered", _host_of_one(registered=True), _TICK_VALUES, _TICK_COMPOSED),
]

_EACH_GRAPH = pytest.mark.parametrize("selected", _GRAPHS, ids=lambda selected: selected.name)


class _Missing:
    pass


class _Needs:
    def __init__(self, missing: _Missing) -> None:
        self.missing = missing


def _plant_missing(registry: RecordingRegistry) -> None:
    registry.service(_Needs, lifetime=Lifetime.PROCESS)


def _plant_second_owner(registry: RecordingRegistry) -> None:
    registry.service(HubTokens, lifetime=Lifetime.PROCESS)


def _plant_command_lifetime(registry: RecordingRegistry) -> None:
    registry.service(_Missing, lifetime=Lifetime.COMMAND)


type Check = Callable[[RecordingRegistry, _Selected], list[str]]

_CHECKS: list[tuple[Check, Callable[[RecordingRegistry], None]]] = [
    (lambda graph, selected: graph_builds(graph, HOST_LIFETIMES, selected.values), _plant_missing),
    (lambda graph, _: duplicate_owners(graph), _plant_second_owner),
    (lambda graph, _: lifetime_violations(graph, HOST_LIFETIMES), _plant_command_lifetime),
]


@_EACH_GRAPH
@pytest.mark.parametrize(("check", "plant"), _CHECKS)
def test_each_selected_graph_passes_each_check_and_fails_its_planted_violation(
    selected: _Selected, check: Check, plant: Callable[[RecordingRegistry], None]
) -> None:
    assert check(selected.graph(), selected) == []
    planted = selected.graph()
    plant(planted)
    assert check(planted, selected)


@_EACH_GRAPH
def test_each_selected_graph_keeps_the_registration_rules(selected: _Selected) -> None:
    graph = selected.graph()
    assert alias_identity_violations(graph) == []
    assert role_key_violations(graph) == []
    assert default_factory_violations(graph) == []
    assert typed_accessor_violations(graph) == []
    assert legacy_registrations(graph) == []


@_EACH_GRAPH
def test_each_selected_graph_composes_what_its_verbs_resolve(selected: _Selected) -> None:
    graph = selected.graph()
    keys = {entry.key for entry in graph.entries if entry.kind in OWNING or entry.kind is Kind.ALIAS}
    assert [key for key in selected.composed if key not in keys] == []
