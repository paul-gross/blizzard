"""The host infrastructure graph owns resources and shares store adapters."""

from pathlib import Path
from typing import Any, cast

import pytest
from sqlalchemy import Engine

from tests.support.composed_host import settings_application
from tests.support.container_guards import graph_builds
from tests.support.host_files import host_config_of
from tests.support.host_runner_graph import FakeResume, FakeWiring, built_runner
from winter_fleet.foundation.clock import IClock, IMonotonicClock, SystemClock, SystemMonotonicClock
from winter_fleet.foundation.platform_tracing.handle import DisabledPlatformTracing, IPlatformTracing
from winter_fleet.foundation.registry.interface import Lifetime, ServiceAbsent, port
from winter_fleet.foundation.registry.internal.recording import RecordingRegistry
from winter_fleet.foundation.registry.internal.translation import HOST_LIFETIMES, build_container
from winter_fleet.foundation.registry.scopes import OwnedChild, ScopeValues, supply
from winter_fleet.runner.composition import (
    build_host_of_one,
    build_host_process,
)
from winter_fleet.runner.config import RunnerConfig, SubscriptionDeclaration
from winter_fleet.runner.host_config import HostConfig
from winter_fleet.runner.host_root import HostRoot, open_host_infrastructure, register_host_infrastructure
from winter_fleet.runner.host_settings_reader import HostSettingsInForce, HostSettingsReader
from winter_fleet.runner.hosting.model import (
    RunnerProcess,
)
from winter_fleet.runner.hosting.reconcile import (
    HostRunnerRoster,
    HostRunnerSet,
    HostRunnerSets,
    LiveRunner,
)
from winter_fleet.runner.hub.host_identity import IReadHostIdentityRepository, IWriteHostIdentityRepository
from winter_fleet.runner.hub.host_options import HostHubOptions
from winter_fleet.runner.hub.internal.host_infrastructure import HostHubTransport
from winter_fleet.runner.loop.host_tick import HostTick, HostTickInForce
from winter_fleet.runner.loop.wake import WakeSignals
from winter_fleet.runner.settings.authoring import HostSettingsAuthoring, HostSettingsValidator
from winter_fleet.runner.settings.ports import IWakeDrivers
from winter_fleet.runner.settings.wiring import HOST_SETTINGS_AUTHORING_ABSENT
from winter_fleet.runner.store.internal.host_infrastructure import open_engine
from winter_fleet.runner.stores import HostStores
from winter_fleet.runner.subscriptions.internal.usage_http_client import LazyUsageHttpClient
from winter_fleet.runner.tracing.bounded_export import BoundedTraceExporters
from winter_fleet.runner.tracing.config import RunnerTracingConfig
from winter_fleet.runner.tracing.host_options import HostTracingOptions, LentPlatformTracing, LentReceivedTelemetry
from winter_fleet.runner.tracing.internal.host_infrastructure import (
    HarnessSpanCounter,
    LogBounds,
    MetricBounds,
    SpanCounter,
)
from winter_fleet.runner.tracing.receiving import TelemetryReceiver
from winter_fleet.runner.usage.external_usage_sample import IAttemptLaneRoster
from winter_fleet.runner.wiring import HOST_SETTINGS_IN_FORCE_ABSENT, HostRuntimeOptions


@pytest.mark.parametrize("settings_in_force", [False, True])
@pytest.mark.parametrize("registered", [False, True])
def test_infrastructure_graph_builds_and_shares_host_store_ports(
    tmp_path: Path, registered: bool, settings_in_force: bool
) -> None:
    registry = RecordingRegistry()
    for key in (
        RunnerConfig,
        HostConfig,
        IClock,
        IMonotonicClock,
        HostHubOptions,
        HostTracingOptions,
        LentPlatformTracing,
        LentReceivedTelemetry,
        HostRuntimeOptions,
        IAttemptLaneRoster,
    ):
        registry.context(port(key), lifetime=Lifetime.PROCESS)
    registry.context(port(HostTickInForce[SubscriptionDeclaration]), lifetime=Lifetime.PROCESS)
    register_host_infrastructure(registry, registered=registered, settings_in_force=settings_in_force)
    values = ScopeValues(
        (
            supply(port(RunnerConfig), RunnerConfig(root=tmp_path, db_url="sqlite://")),
            supply(port(HostConfig), HostConfig(root=tmp_path, db_url="sqlite://")),
            supply(port(IClock), SystemClock()),
            supply(port(IMonotonicClock), SystemMonotonicClock()),
            supply(port(HostRuntimeOptions), HostRuntimeOptions({})),
            supply(port(HostTickInForce[SubscriptionDeclaration]), HostTickInForce(HostTick(), ())),
            supply(port(IAttemptLaneRoster), HostRunnerRoster()),
            supply(
                port(HostHubOptions),
                HostHubOptions("http://localhost", "token" if registered else "", lambda: ()),
            ),
            supply(
                port(HostTracingOptions),
                HostTracingOptions(RunnerTracingConfig(), {}, ()),
            ),
            supply(port(LentPlatformTracing), LentPlatformTracing(DisabledPlatformTracing())),
            supply(port(LentReceivedTelemetry), LentReceivedTelemetry()),
        )
    )
    assert graph_builds(registry, HOST_LIFETIMES, values) == []
    owner = build_container(registry, HOST_LIFETIMES, owner="host", values=values)
    try:
        stores = owner.resolver.get(HostStores)
        assert owner.resolver.get(IReadHostIdentityRepository) is stores.host_identity
        assert owner.resolver.get(IWriteHostIdentityRepository) is stores.host_identity
        assert owner.resolver.get(LazyUsageHttpClient).built_client is None
    finally:
        owner.close()


@pytest.mark.parametrize("settings_in_force", [False, True])
@pytest.mark.parametrize("registered", [False, True])
def test_production_opener_acquires_the_complete_graph(
    tmp_path: Path, registered: bool, settings_in_force: bool
) -> None:
    config = RunnerConfig(root=tmp_path, db_url="sqlite://")
    owner = open_host_infrastructure(
        config,
        SystemClock(),
        SystemMonotonicClock(),
        HostRuntimeOptions({}),
        HostHubOptions("http://localhost", "token" if registered else "", lambda: ()),
        HostTracingOptions(config.tracing, {}, ()),
        tick_in_force=HostTickInForce(HostTick(), ()),
        roster=HostRunnerRoster(),
        host_config=HostConfig(root=tmp_path, db_url=config.db_url),
        settings_in_force=settings_in_force,
        store_hosts=False,
    )
    owner.close()


def test_engine_is_disposed_if_instrumentation_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Engine:
        disposed = False

        def dispose(self) -> None:
            self.disposed = True

    class Tracing:
        def instrument_engine(self, engine: object) -> None:
            raise ValueError("instrumentation refused")

    engine = Engine()

    def create_engine(url: str) -> Engine:
        return engine

    monkeypatch.setattr("winter_fleet.runner.store.internal.host_infrastructure.create_engine_from_url", create_engine)
    opening = open_engine(RunnerConfig(root=tmp_path, db_url="sqlite://"), cast(IPlatformTracing, Tracing()))
    with pytest.raises(ValueError, match="instrumentation refused"):
        next(opening)
    assert engine.disposed


def test_production_host_and_root_share_canonical_infrastructure(tmp_path: Path) -> None:
    config = RunnerConfig(root=tmp_path, db_url="sqlite://")
    clock, monotonic = SystemClock(), SystemMonotonicClock()
    host_config = HostConfig(root=tmp_path, db_url=config.db_url)
    host = build_host_of_one(config, host_config, clock=clock, monotonic_clock=monotonic)
    root = HostRoot[Any, Any].serving(host, host_config)
    try:
        resolver, infrastructure = root.owner.resolver, host.infrastructure.resolver
        for key in (HostStores, IMonotonicClock, TelemetryReceiver, HostTickInForce[SubscriptionDeclaration]):
            assert resolver.get(key) is infrastructure.get(key)
        assert resolver.get(IClock) is infrastructure.get(IClock) is clock
        assert resolver.get(IMonotonicClock) is monotonic
        receiver = infrastructure.get(TelemetryReceiver)
        assert resolver.get(SpanCounter).value is receiver.span_counter
        assert resolver.get(HarnessSpanCounter).value is receiver.harness_span_counter
        assert receiver.span_counter is not receiver.harness_span_counter
        assert resolver.get(MetricBounds).value is receiver.metric_bounds
        assert resolver.get(LogBounds).value is receiver.log_bounds
        assert receiver.metric_bounds is not receiver.log_bounds
        exporters = resolver.get(BoundedTraceExporters)
        exporter = cast("Any", object())
        assert exporters.for_exporter(exporter) is exporters.for_exporter(exporter)
    finally:
        root.close()
        host.close()


def test_borrowed_root_has_own_runner_set_and_does_not_close_existing_set(tmp_path: Path) -> None:
    config = RunnerConfig(root=tmp_path, db_url="sqlite://")
    host_config = HostConfig(root=tmp_path, db_url=config.db_url)
    host = build_host_of_one(config, host_config, clock=SystemClock())
    first = HostRoot[FakeWiring, FakeResume].attach(host.infrastructure, host, host_config, eager=())
    second = HostRoot[FakeWiring, FakeResume].attach(host.infrastructure, host, host_config, eager=())
    try:
        assert first.owner is second.owner
        assert first.runners is not second.runners
        second.close()
        child = first.runners.open_runner(built_runner("rn_other"))
        assert child is not None
        child.close()
    finally:
        first.close()
        host.close()


def test_each_root_binds_a_set_the_registered_factory_opened(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = RunnerConfig(root=tmp_path, db_url="sqlite://")
    host_config = HostConfig(root=tmp_path, db_url=config.db_url)
    opened: list[HostRunnerSet[Any, Any, Any]] = []
    open_set = HostRunnerSets.open

    def recording(self: HostRunnerSets) -> HostRunnerSet[Any, Any, Any]:
        opened.append(open_set(self))
        return opened[-1]

    monkeypatch.setattr(HostRunnerSets, "open", recording)
    host = build_host_of_one(config, host_config, clock=SystemClock())
    first = HostRoot[FakeWiring, FakeResume].attach(host.infrastructure, host, host_config, eager=())
    second = HostRoot[FakeWiring, FakeResume].attach(host.infrastructure, host, host_config, eager=())
    try:
        assert opened == [first.runners, second.runners]
        assert first.runners is host.infrastructure.resolver.get(HostRunnerSet[Any, Any, Any])
    finally:
        second.close()
        first.close()
        host.close()


def test_borrowed_tracing_is_not_shutdown_by_host(tmp_path: Path) -> None:
    class Tracing(DisabledPlatformTracing):
        stopped = False

        def shutdown(self, timeout: float) -> None:
            self.stopped = True

    tracing = Tracing()
    host = build_host_of_one(
        RunnerConfig(root=tmp_path, db_url="sqlite://"),
        HostConfig(root=tmp_path, db_url="sqlite://"),
        clock=SystemClock(),
        platform_tracing=tracing,
    )
    host.close()
    assert not tracing.stopped


def test_settings_initialization_failure_closes_engine_and_preserves_primary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from winter_fleet.foundation.store.engine import create_engine_from_url

    engine = create_engine_from_url("sqlite://")
    disposed: list[str] = []
    original_dispose = engine.dispose

    def dispose() -> None:
        disposed.append("engine")
        original_dispose()
        raise OSError("dispose refused")

    def fail_settings(*args: object, **kwargs: object) -> None:
        raise ValueError("settings refused")

    def open_test_engine(url: str) -> Any:
        return engine

    monkeypatch.setattr(engine, "dispose", dispose)
    monkeypatch.setattr(
        "winter_fleet.runner.store.internal.host_infrastructure.create_engine_from_url", open_test_engine
    )
    monkeypatch.setattr("winter_fleet.runner.host_settings_reader.HostSettingsInForce.__init__", fail_settings)
    config = RunnerConfig(root=tmp_path, db_url="sqlite://")
    with pytest.raises(ValueError, match="settings refused") as failure:
        build_host_process(host_config_of(config))
    assert disposed == ["engine"]
    assert "dispose refused" in "".join(failure.value.__notes__)


def test_runner_closes_before_owned_infrastructure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    journal: list[str] = []

    class Runner:
        runner_id = "rn_one"

    class Child:
        def close(self, *_failure: BaseException) -> None:
            journal.append("runner")

    config = RunnerConfig(root=tmp_path, db_url="sqlite://", hub_url="http://localhost")
    host_config = HostConfig(root=tmp_path, db_url=config.db_url)
    host = build_host_of_one(config, host_config, clock=SystemClock(), host_token="token")
    transport = host.infrastructure.resolver.get(HostHubTransport | None)
    assert transport is not None
    engine_close, usage_close, hub_close = (
        host.infrastructure.resolver.get(Engine).dispose,
        host.infrastructure.resolver.get(LazyUsageHttpClient).close,
        transport.client.close,
    )

    def engine() -> None:
        journal.append("engine")
        engine_close()

    def usage() -> None:
        journal.append("usage")
        usage_close()

    def hub() -> None:
        journal.append("hub")
        hub_close()

    monkeypatch.setattr(host.infrastructure.resolver.get(Engine), "dispose", engine)
    monkeypatch.setattr(host.infrastructure.resolver.get(LazyUsageHttpClient), "close", usage)
    monkeypatch.setattr(transport.client, "close", hub)
    root = HostRoot[FakeWiring, FakeResume].serving(host, host_config)
    root.runners.place(LiveRunner(cast("RunnerProcess", Runner()), FakeResume(), child=cast("OwnedChild", Child())))
    root.close()
    assert journal == ["runner"]
    host.close()
    assert set(journal) == {"runner", "engine", "usage", "hub"}
    assert journal[0] == "runner"


@pytest.mark.parametrize("fail_resources", [False, True])
def test_failed_runner_close_still_attempts_every_owned_finalizer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fail_resources: bool
) -> None:
    journal: list[str] = []

    class Runner:
        runner_id = "rn_one"

    class Child:
        def close(self, *_failure: BaseException) -> None:
            journal.append("runner")
            raise ValueError("runner close refused")

    config = RunnerConfig(root=tmp_path, db_url="sqlite://", hub_url="http://localhost")
    host_config = HostConfig(root=tmp_path, db_url=config.db_url)
    host = build_host_of_one(config, host_config, clock=SystemClock(), host_token="token")
    transport = host.infrastructure.resolver.get(HostHubTransport | None)
    assert transport is not None
    engine_close, usage_close, hub_close = (
        host.infrastructure.resolver.get(Engine).dispose,
        host.infrastructure.resolver.get(LazyUsageHttpClient).close,
        transport.client.close,
    )

    def engine() -> None:
        journal.append("engine")
        engine_close()
        if fail_resources:
            raise OSError("engine close refused")

    def usage() -> None:
        journal.append("usage")
        usage_close()
        if fail_resources:
            raise OSError("usage close refused")

    def hub() -> None:
        journal.append("hub")
        hub_close()
        if fail_resources:
            raise OSError("hub close refused")

    monkeypatch.setattr(host.infrastructure.resolver.get(Engine), "dispose", engine)
    monkeypatch.setattr(host.infrastructure.resolver.get(LazyUsageHttpClient), "close", usage)
    monkeypatch.setattr(transport.client, "close", hub)
    root = HostRoot[FakeWiring, FakeResume].attach(host.infrastructure, host, host_config, owns_owner=True)
    root.runners.place(LiveRunner(cast("RunnerProcess", Runner()), FakeResume(), child=cast("OwnedChild", Child())))
    with pytest.raises(ValueError, match="runner close refused") as failure:
        root.close()
    assert journal[0] == "runner"
    assert set(journal) == {"runner", "engine", "usage", "hub"}
    if fail_resources:
        assert "closing the process scope after it also failed" in "".join(failure.value.__notes__)


def test_a_root_refuses_a_host_config_other_than_the_one_its_host_was_built_from(tmp_path: Path) -> None:
    config = RunnerConfig(root=tmp_path, db_url="sqlite://")
    host_config = HostConfig(root=tmp_path, db_url=config.db_url)
    host = build_host_of_one(config, host_config, clock=SystemClock())
    try:
        with pytest.raises(ValueError, match="not the one its host was built from"):
            HostRoot[Any, Any].serving(host, HostConfig(root=tmp_path, db_url=config.db_url))
        assert host.infrastructure.resolver.get(HostConfig) is host_config
    finally:
        host.close()


def test_the_standalone_graph_reads_settings_but_holds_none_in_force(tmp_path: Path) -> None:
    config = RunnerConfig(root=tmp_path, db_url="sqlite://")
    host_config = HostConfig(root=tmp_path, db_url=config.db_url)
    host = build_host_of_one(config, host_config, clock=SystemClock())
    try:
        resolver = host.infrastructure.resolver
        reader = resolver.get(HostSettingsReader)
        assert reader.host is host_config and reader.store is host.infrastructure.resolver.get(HostStores).settings
        assert resolver.get(HostSettingsValidator) is reader
        assert resolver.get(IWakeDrivers) is resolver.get(WakeSignals)
        for key, label in (
            (HostSettingsInForce, HOST_SETTINGS_IN_FORCE_ABSENT),
            (HostSettingsAuthoring, HOST_SETTINGS_AUTHORING_ABSENT),
        ):
            with pytest.raises(ServiceAbsent) as refused:
                resolver.get(key)
            assert refused.value.label == label
        assert resolver.get(HostSettingsInForce | None) is None
        assert resolver.get(HostSettingsAuthoring | None) is None
        assert settings_application(host) is None
    finally:
        host.close()
