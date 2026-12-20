"""Each runner child registers its hub, harness, tracing and settings collaborators in the production host graph, its
roster entry carries the very holders the child resolves, and its opening builds the rest."""

import functools
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from tests.support.host_files import host_config_of
from tests.support.served_host_root import served_host_root
from winter_fleet.foundation.registry.interface import Lifetime
from winter_fleet.foundation.registry.internal.recording import Kind, RecordingRegistry
from winter_fleet.foundation.registry.scopes import OwnedChild
from winter_fleet.foundation.trace_export.settings import TracingSettings
from winter_fleet.runner import edge_wiring
from winter_fleet.runner import wiring as runner_wiring
from winter_fleet.runner.composition import (
    RunnerCompose,
    RunnerHarnessAssembly,
    RunnerHarnessKey,
    SpawnerExecutor,
    runner_settings_reader,
    runner_settings_seed,
)
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.events.publisher import IRunnerEventPublisher
from winter_fleet.runner.harness.harness_set import HarnessSets
from winter_fleet.runner.host_config import BuiltRunner, HostConfig, RunnerEntry
from winter_fleet.runner.host_layout import HostLayout
from winter_fleet.runner.host_root import register_host_infrastructure
from winter_fleet.runner.host_settings_reader import HostSettingsReader
from winter_fleet.runner.hosting.model import (
    RunnerProcess,
)
from winter_fleet.runner.hosting.retirement import HubNoticedRetirement
from winter_fleet.runner.hub import wiring as hub_wiring
from winter_fleet.runner.hub.flags import FlagsHolder
from winter_fleet.runner.hub.held_token import HubTokenHolder
from winter_fleet.runner.hub.host_registration import IRunnerRetirements
from winter_fleet.runner.hub.hub_version import HubVersionHolder
from winter_fleet.runner.hub.identity import (
    HubRunnerBinding,
    ICurrentRunnerIdentity,
    IdentityVerdictHolder,
    IRecordRunnerRetired,
    RunnerIdentityHolder,
)
from winter_fleet.runner.hub.identity_service import RetiredRunnerWatch
from winter_fleet.runner.hub.internal.http_hub import RunnerIdentityTransport
from winter_fleet.runner.hub.sealed_tokens import RunnerHubTokenSource
from winter_fleet.runner.lifecycle.registration import ISeedRunnerSettings
from winter_fleet.runner.settings.ports import IWriteRunnerSettings
from winter_fleet.runner.settings_reader import RunnerSettingsReader
from winter_fleet.runner.tracing.replay import LeaseTraceReplay, ReplayTracingConfig
from winter_fleet.runner.tracing.runner_export import RunnerTraceExport
from winter_fleet.runner.tracing.sweep import LeaseTraceSweep
from winter_fleet.runner.transactions import IRunnerTransactions
from winter_fleet.runner.usage.external_usage_sample import IRunnerAttemptRecords, IRunnerEventPublishers
from winter_fleet.runner.usage.repository import IWriteExternalUsageAttemptRepository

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
    RunnerProcess: Kind.FACTORY,
}

#: The ports a runner child aliases onto one of the collaborators it owns.
_ALIASES: dict[object, object] = {
    ICurrentRunnerIdentity: RunnerIdentityHolder,
    IRecordRunnerRetired: HubNoticedRetirement,
}


def _production() -> RecordingRegistry:
    registry = RecordingRegistry()
    runner_wiring.register_infrastructure_contexts(registry)
    register_host_infrastructure(registry)
    return registry


def test_each_runner_collaborator_is_owned_once_at_runner_lifetime() -> None:
    entries = _production().entries
    owners = {
        key: [(entry.kind, entry.lifetime) for entry in entries if entry.key == key and entry.kind is not Kind.ALIAS]
        for key in _OWNED
    }
    assert owners == {key: [(kind, Lifetime.RUNNER)] for key, kind in _OWNED.items()}


def test_each_hub_port_aliases_the_collaborator_it_names() -> None:
    entries = _production().entries
    aliases = {
        port: [entry.target_key for entry in entries if entry.key == port and entry.kind is Kind.ALIAS]
        for port in _ALIASES
    }
    assert aliases == {port: [target] for port, target in _ALIASES.items()}


def _entry(config: RunnerConfig) -> RunnerEntry:
    """The one ``[[runner]]`` ``config``'s host file declares, so its child builds a settings reader over it."""
    (entry,) = host_config_of(config).runners
    return entry


@pytest.fixture
def _child(tmp_path: Path) -> Iterator[tuple[RunnerProcess, OwnedChild]]:
    with served_host_root(tmp_path) as (_, production, config):
        yield production.runners.open_composed(BuiltRunner("rn_000a", config, entry=_entry(config)))


def test_the_runner_carries_the_childs_holders(_child: tuple[RunnerProcess, OwnedChild]) -> None:
    runner, child = _child
    resolver = child.resolver
    assert runner.runner_id == resolver.get(BuiltRunner).id
    assert resolver.get(ICurrentRunnerIdentity) is runner.identity
    assert runner.identity is resolver.get(RunnerIdentityHolder)
    assert runner.identity_verdict is resolver.get(IdentityVerdictHolder)


def test_the_host_reaches_each_runners_watch_attempts_and_publisher_through_its_child(tmp_path: Path) -> None:
    with served_host_root(tmp_path) as (host, root, config):
        runner, child = root.runners.open_composed(BuiltRunner("rn_000a", config, entry=_entry(config)))
        host_resolver, resolver = host.infrastructure.resolver, child.resolver
        assert host_resolver.get(IRunnerRetirements).of(runner.runner_id) is resolver.get(RetiredRunnerWatch)
        assert host_resolver.get(IRunnerAttemptRecords).of(runner.runner_id) is resolver.get(
            IWriteExternalUsageAttemptRepository
        )
        assert host_resolver.get(IRunnerEventPublishers).of(runner.runner_id) is resolver.get(
            IRunnerEventPublisher | None
        )
        assert host_resolver.get(IRunnerRetirements).of("rn_unheld") is None


def test_a_runner_childs_opening_builds_what_its_roster_entry_does_not_take(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    built: list[object] = []

    def recording[**P, T](provider: Callable[P, T]) -> Callable[P, T]:
        @functools.wraps(provider)
        def provide(*args: P.args, **kwargs: P.kwargs) -> T:
            value = provider(*args, **kwargs)
            built.append(value)
            return value

        return provide

    monkeypatch.setattr(edge_wiring, "runner_settings_reader", recording(edge_wiring.runner_settings_reader))
    monkeypatch.setattr(edge_wiring, "runner_hub_token", recording(edge_wiring.runner_hub_token))
    with served_host_root(tmp_path) as (_, root, config):
        child = root.runners.open_runner(BuiltRunner("rn_000a", config, entry=_entry(config)))
        assert child is not None
        built_by_opening = tuple(built)
        reader = child.resolver.get(RunnerSettingsReader | None)
        assert reader is not None
        assert sorted(map(id, built_by_opening)) == sorted(map(id, (reader, child.resolver.get(HubTokenHolder))))


def test_a_runner_childs_opening_builds_its_identity_and_flags_before_anything_resolves_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    built: dict[str, list[object]] = {"identity": [], "flags": []}

    def recording[**P, T](kind: str, provider: Callable[P, T]) -> Callable[P, T]:
        @functools.wraps(provider)
        def provide(*args: P.args, **kwargs: P.kwargs) -> T:
            value = provider(*args, **kwargs)
            built[kind].append(value)
            return value

        return provide

    monkeypatch.setattr(hub_wiring, "seeded_runner_identity", recording("identity", hub_wiring.seeded_runner_identity))
    monkeypatch.setattr(edge_wiring, "runner_flags", recording("flags", edge_wiring.runner_flags))
    with served_host_root(tmp_path) as (_, root, config):
        child = root.runners.open_runner(BuiltRunner("rn_000a", config))
        assert child is not None
        assert [len(values) for values in built.values()] == [1, 1]
        assert built == {
            "identity": [child.resolver.get(RunnerIdentityHolder)],
            "flags": [child.resolver.get(FlagsHolder)],
        }


_UNREAD = cast("Any", SimpleNamespace())


def _config(tmp_path: Path) -> RunnerConfig:
    return RunnerConfig(root=tmp_path, db_url=HostLayout(tmp_path).default_db_url, hub_url="http://127.0.0.1:9")


def _settings_reader(*, settings: bool, entry: RunnerEntry | None) -> RunnerSettingsReader | None:
    built = BuiltRunner("rn_000a", cast("RunnerConfig", _UNREAD), entry=entry)
    return runner_settings_reader(
        built,
        cast("HostConfig", _UNREAD),
        RunnerCompose(settings=settings),
        cast("IWriteRunnerSettings", _UNREAD),
        cast("HostSettingsReader", _UNREAD),
    )


def test_a_runner_reads_no_settings_when_its_compose_options_read_none_or_it_projected_from_no_entry(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    assert _settings_reader(settings=False, entry=_entry(config)) is None
    assert _settings_reader(settings=True, entry=None) is None


def test_a_runner_seeds_its_settings_only_from_an_authored_entry(tmp_path: Path) -> None:
    store = cast("IWriteRunnerSettings", _UNREAD)
    transactions = cast("IRunnerTransactions", _UNREAD)
    seed = object()
    entry = _entry(_config(tmp_path))

    def seeder(_store: IWriteRunnerSettings, _transactions: IRunnerTransactions) -> object:
        return seed

    def reader(authored: object) -> RunnerSettingsReader:
        return cast("RunnerSettingsReader", SimpleNamespace(entry=replace(entry, authored=authored), seeder=seeder))

    assert runner_settings_seed(None, store, transactions) is None
    assert runner_settings_seed(reader(None), store, transactions) is None
    assert runner_settings_seed(reader(_UNREAD), store, transactions) is seed
