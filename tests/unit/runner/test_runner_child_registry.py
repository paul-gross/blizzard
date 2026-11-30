"""Each runner child registers its hub, harness, tracing and settings collaborators, in the production and the stand-in host
graphs alike, and its runner carries the very instances the child resolves."""

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from blizzard.foundation.registry.interface import Lifetime
from blizzard.foundation.registry.internal.recording import Kind
from blizzard.foundation.registry.legacy import LegacyRegistry
from blizzard.foundation.registry.scopes import OwnedChild
from blizzard.foundation.trace_export.settings import TracingSettings
from blizzard.runner import wiring as runner_wiring
from blizzard.runner.composition import (
    RunnerHarnessAssembly,
    RunnerHarnessKey,
    RunnerProcess,
    SpawnerExecutor,
)
from blizzard.runner.config import RunnerConfig
from blizzard.runner.events.publisher import IRunnerEventPublisher
from blizzard.runner.harness.harness_set import HarnessSets
from blizzard.runner.host_config import BuiltRunner, RunnerEntry
from blizzard.runner.host_root import RUNNER_EAGER, HostRoot, register_host, register_host_infrastructure
from blizzard.runner.hosting.retirement import HubNoticedRetirement
from blizzard.runner.hub.flags import FlagsHolder
from blizzard.runner.hub.held_token import HubTokenHolder
from blizzard.runner.hub.hub_version import HubVersionHolder
from blizzard.runner.hub.identity import (
    HubRunnerBinding,
    ICurrentRunnerIdentity,
    IdentityVerdictHolder,
    IRecordRunnerRetired,
    RunnerIdentityHolder,
)
from blizzard.runner.hub.identity_service import RetiredRunnerWatch
from blizzard.runner.hub.internal.http_hub import RunnerIdentityTransport
from blizzard.runner.hub.sealed_tokens import RunnerHubTokenSource
from blizzard.runner.lifecycle.registration import ISeedRunnerSettings
from blizzard.runner.settings_reader import RunnerSettingsReader
from blizzard.runner.tracing.replay import LeaseTraceReplay, ReplayTracingConfig
from blizzard.runner.tracing.runner_export import RunnerTraceExport
from blizzard.runner.tracing.sweep import LeaseTraceSweep
from tests.support.host_files import host_config_of
from tests.support.served_host_root import served_host_root

#: Every collaborator a runner child owns, and the kind of its registration.
_OWNED: dict[object, Kind] = {
    HubRunnerBinding: Kind.FACTORY,
    HubVersionHolder: Kind.SERVICE,
    RunnerIdentityHolder: Kind.FACTORY,
    IdentityVerdictHolder: Kind.FACTORY,
    RunnerHubTokenSource: Kind.FACTORY,
    HubTokenHolder: Kind.FACTORY,
    RunnerIdentityTransport: Kind.RESOURCE,
    HubNoticedRetirement: Kind.FACTORY,
    RetiredRunnerWatch: Kind.FACTORY,
    FlagsHolder: Kind.FACTORY,
    IRunnerEventPublisher | None: Kind.FACTORY,
    SpawnerExecutor: Kind.RESOURCE,
    TracingSettings: Kind.FACTORY,
    ReplayTracingConfig: Kind.FACTORY,
    RunnerHarnessAssembly: Kind.FACTORY,
    HarnessSets: Kind.RESOURCE,
    RunnerHarnessKey: Kind.FACTORY,
    RunnerTraceExport: Kind.RESOURCE,
    LeaseTraceSweep | None: Kind.FACTORY,
    LeaseTraceReplay: Kind.FACTORY,
    RunnerSettingsReader | None: Kind.FACTORY,
    ISeedRunnerSettings | None: Kind.FACTORY,
    RunnerProcess: Kind.LEAF,
}

#: The ports a runner child aliases onto one of the collaborators it owns.
_ALIASES: dict[object, object] = {
    ICurrentRunnerIdentity: RunnerIdentityHolder,
    IRecordRunnerRetired: HubNoticedRetirement,
}


def _production() -> LegacyRegistry:
    registry = LegacyRegistry()
    runner_wiring.register_infrastructure_contexts(registry)
    register_host_infrastructure(registry)
    return registry


def _stand_in() -> LegacyRegistry:
    registry = LegacyRegistry()
    register_host(registry)
    return registry


_GRAPHS: dict[str, Callable[[], LegacyRegistry]] = {"production": _production, "stand-in": _stand_in}


@pytest.mark.parametrize("graph", sorted(_GRAPHS))
def test_each_runner_collaborator_is_owned_once_at_runner_lifetime(graph: str) -> None:
    entries = _GRAPHS[graph]().entries
    owners = {
        key: [(entry.kind, entry.lifetime) for entry in entries if entry.key == key and entry.kind is not Kind.ALIAS]
        for key in _OWNED
    }
    assert owners == {key: [(kind, Lifetime.RUNNER)] for key, kind in _OWNED.items()}


@pytest.mark.parametrize("graph", sorted(_GRAPHS))
def test_each_hub_port_aliases_the_collaborator_it_names(graph: str) -> None:
    entries = _GRAPHS[graph]().entries
    aliases = {
        port: [entry.target_key for entry in entries if entry.key == port and entry.kind is Kind.ALIAS]
        for port in _ALIASES
    }
    assert aliases == {port: [target] for port, target in _ALIASES.items()}


def _entry(config: RunnerConfig) -> RunnerEntry:
    """The one ``[[runner]]`` ``config``'s host file declares, so its child builds a settings reader over it."""
    (entry,) = host_config_of(config).runners
    return entry


@pytest.fixture(params=sorted(_GRAPHS))
def _child(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[tuple[RunnerProcess, OwnedChild]]:
    with served_host_root(tmp_path) as (host, production, config):
        built = BuiltRunner("rn_000a", config, entry=_entry(config))
        if request.param == "production":
            yield production.runners.open_composed(built)
            return
        root = HostRoot[Any, Any].serving(host, host_config_of(config), registry=_stand_in())
        try:
            yield root.runners.open_composed(built)
        finally:
            root.close()


def test_the_runner_carries_the_childs_collaborators(_child: tuple[RunnerProcess, OwnedChild]) -> None:
    runner, child = _child
    resolver = child.resolver
    assert resolver.get(ICurrentRunnerIdentity) is runner.identity
    assert runner.identity is resolver.get(RunnerIdentityHolder)
    assert runner.identity_verdict is resolver.get(IdentityVerdictHolder)
    assert runner.retirement is resolver.get(RetiredRunnerWatch)
    assert runner.hub_token is resolver.get(HubTokenHolder)
    assert runner.events is resolver.get(IRunnerEventPublisher | None)
    assert runner.flags is resolver.get(FlagsHolder)
    assert runner.hub_version is resolver.get(HubVersionHolder)
    assert runner.harness_sets is resolver.get(HarnessSets)
    assert runner.harness_key is resolver.get(RunnerHarnessKey)
    assert runner.trace_settings is resolver.get(TracingSettings)
    assert runner.trace_sweep is resolver.get(LeaseTraceSweep | None)
    assert runner.trace_replay is resolver.get(LeaseTraceReplay)
    assert runner.settings_reader is resolver.get(RunnerSettingsReader | None)
    assert runner.settings_reader is not None
    assert runner.settings_seed is resolver.get(ISeedRunnerSettings | None)


def test_a_runner_child_builds_its_identity_harness_sets_and_flags_ahead_of_its_runner() -> None:
    assert (RunnerIdentityHolder, HarnessSets, FlagsHolder, RunnerProcess) == RUNNER_EAGER
