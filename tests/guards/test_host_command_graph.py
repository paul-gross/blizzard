"""Each graph a stopped-host verb selects validates on the host's lifetimes and keeps every registration rule: the
command root's bare graph (``token set``, the record verbs, ``prompt clear`` and ``install``), the root beside the
runner service ``add`` and ``retire`` pass it, and ``tick``'s host of one. Each guard rejects a planted fault: a second
owner, a ``COMMAND``-lifetime registration, a missing dependency."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import pytest

from tests.support.container_guards import (
    alias_identity_violations,
    default_factory_violations,
    duplicate_owners,
    graph_builds,
    lifetime_violations,
    role_key_violations,
    typed_accessor_violations,
)
from tests.support.recorded_graphs import HOST_COMMAND_GRAPHS, HOSTS_OF_ONE
from winter_fleet.foundation.registry.interface import Lifetime
from winter_fleet.foundation.registry.internal.recording import OWNING, Kind, RecordingRegistry
from winter_fleet.foundation.registry.internal.translation import HOST_LIFETIMES
from winter_fleet.foundation.registry.scopes import ScopeValues
from winter_fleet.runner.host_file_runners import HostedEntries, HostFileRunners
from winter_fleet.runner.host_record_seed import HostRecordReads, HostRecordSeed
from winter_fleet.runner.host_records.service import HostRecordServices
from winter_fleet.runner.host_records_live import HostRecordsReconcile
from winter_fleet.runner.host_seeding import HostedRunnerSeeder
from winter_fleet.runner.host_settings_reader import HostSettingsReader
from winter_fleet.runner.hosting.roster import IReadHostRoster
from winter_fleet.runner.hosting.service import HostedRunnerService
from winter_fleet.runner.hub.sealed_tokens import HubTokens
from winter_fleet.runner.process.child_env import ToolProfileHolder
from winter_fleet.runner.store.runner_bound import RunnerSettingsAdapters

#: What the command root composes for every verb that opens it.
_COMPOSED: tuple[object, ...] = (
    HostSettingsReader,
    HostRecordServices,
    HostRecordReads,
    HostRecordSeed,
    HubTokens,
    RunnerSettingsAdapters,
    HostedRunnerSeeder,
    IReadHostRoster,
)


@dataclass(frozen=True)
class _Selected:
    """One graph a stopped-host verb selects: how it is recorded, the values it opens with, and what it composes."""

    name: str
    graph: Callable[[], RecordingRegistry]
    values: ScopeValues
    composed: tuple[object, ...]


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

#: What each selected graph composes for its verbs, by the enumerated graph's name.
_COMPOSES: dict[str, tuple[object, ...]] = {
    "host-command-root": _COMPOSED,
    "host-command-add-retire": (*_COMPOSED, HostedRunnerService),
    "tick-unregistered": _TICK_COMPOSED,
    "tick-registered": _TICK_COMPOSED,
}

_GRAPHS = [
    _Selected(graph.name, graph.record, graph.values, _COMPOSES[graph.name])
    for graph in (*HOST_COMMAND_GRAPHS, *HOSTS_OF_ONE)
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


@_EACH_GRAPH
def test_each_selected_graph_composes_what_its_verbs_resolve(selected: _Selected) -> None:
    graph = selected.graph()
    keys = {entry.key for entry in graph.entries if entry.kind in OWNING or entry.kind is Kind.ALIAS}
    assert [key for key in selected.composed if key not in keys] == []
