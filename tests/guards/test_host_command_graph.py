"""The stopped-host command root's bare graph validates on the host's lifetimes and keeps every registration rule, and
each guard rejects a planted fault: a second owner, a ``COMMAND``-lifetime registration, a missing dependency."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from blizzard.cli import command_root
from blizzard.foundation.clock import IClock
from blizzard.foundation.platform_tracing.handle import IPlatformTracing
from blizzard.foundation.registry.interface import Lifetime, port
from blizzard.foundation.registry.internal.recording import OWNING, Kind, RecordingRegistry
from blizzard.foundation.registry.internal.translation import HOST_LIFETIMES
from blizzard.foundation.registry.scopes import ScopeValues, supply
from blizzard.runner import wiring as runner_wiring
from blizzard.runner.cli.host_command_root import AREAS
from blizzard.runner.config import RunnerConfig
from blizzard.runner.host_config import HostConfig
from blizzard.runner.host_record_seed import HostRecordReads, HostRecordSeed
from blizzard.runner.host_records.service import HostRecordServices
from blizzard.runner.host_seeding import HostedRunnerSeeder
from blizzard.runner.host_settings_reader import HostSettingsReader
from blizzard.runner.hosting.roster import IReadHostRoster
from blizzard.runner.hub.sealed_tokens import HubTokens
from blizzard.runner.store.runner_bound import RunnerSettingsAdapters, SettingsSeedClock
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

#: The context values the root opens with; validation reads only their keys.
_VALUES = ScopeValues(
    (
        supply(port(RunnerConfig), object()),
        supply(port(HostConfig), object()),
        supply(port(IClock), object()),
        supply(port(runner_wiring.HostRuntimeOptions), object()),
        supply(port(IPlatformTracing), object()),
    )
)

#: What the root composes for every verb that opens it.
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


class _Missing:
    pass


class _Needs:
    def __init__(self, missing: _Missing) -> None:
        self.missing = missing


def _graph() -> RecordingRegistry:
    return command_root.registered(AREAS)


def _plant_missing(registry: RecordingRegistry) -> None:
    registry.service(_Needs, lifetime=Lifetime.PROCESS)


def _plant_second_owner(registry: RecordingRegistry) -> None:
    registry.service(HubTokens, lifetime=Lifetime.PROCESS)


def _plant_command_lifetime(registry: RecordingRegistry) -> None:
    registry.service(_Missing, lifetime=Lifetime.COMMAND)


type Check = Callable[[RecordingRegistry], list[str]]

_CHECKS: list[tuple[Check, Callable[[RecordingRegistry], None]]] = [
    (lambda graph: graph_builds(graph, HOST_LIFETIMES, _VALUES), _plant_missing),
    (duplicate_owners, _plant_second_owner),
    (lambda graph: lifetime_violations(graph, HOST_LIFETIMES), _plant_command_lifetime),
]


@pytest.mark.parametrize(("check", "plant"), _CHECKS)
def test_the_host_command_graph_passes_each_check_and_fails_its_planted_violation(
    check: Check, plant: Callable[[RecordingRegistry], None]
) -> None:
    assert check(_graph()) == []
    planted = _graph()
    plant(planted)
    assert check(planted)


def test_the_host_command_graph_keeps_the_registration_rules() -> None:
    graph = _graph()
    assert alias_identity_violations(graph) == []
    assert role_key_violations(graph) == []
    assert default_factory_violations(graph) == []
    assert typed_accessor_violations(graph) == []
    assert legacy_registrations(graph) == []


def test_the_host_command_graph_composes_what_every_stopped_host_verb_resolves() -> None:
    graph = _graph()
    keys = {entry.key for entry in graph.entries if entry.kind in OWNING or entry.kind is Kind.ALIAS}
    assert [key for key in _COMPOSED if key not in keys] == []
