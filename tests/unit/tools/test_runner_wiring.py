"""Runner audit wiring uses borrowed engines and the caller's probe."""

from __future__ import annotations

from unittest.mock import Mock

from sqlalchemy import Engine, create_engine, event, text

from tests.support.container_guards import default_factory_violations, duplicate_owners, role_key_violations
from winter_fleet.foundation.clock import IClock, SystemClock
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.registry.interface import Lifetime, port
from winter_fleet.foundation.registry.internal.recording import RecordingRegistry
from winter_fleet.foundation.registry.internal.translation import HOST_LIFETIMES, build_container
from winter_fleet.foundation.registry.scopes import ScopeValues, supply
from winter_fleet.runner import stores as ports
from winter_fleet.runner.auth import wiring as auth
from winter_fleet.runner.harness import wiring as harness
from winter_fleet.runner.host_records import ports as host_record_ports
from winter_fleet.runner.host_records import wiring as host_records
from winter_fleet.runner.hosting import wiring as hosting
from winter_fleet.runner.hub import wiring as hub
from winter_fleet.runner.lifecycle import wiring as lifecycle
from winter_fleet.runner.process.internal.linux_process_probe import LinuxProcessProbe
from winter_fleet.runner.process.probe import IProcessProbe
from winter_fleet.runner.settings import wiring as settings
from winter_fleet.runner.store.errors import RunnerStoreErrorFactory
from winter_fleet.runner.store.scoped import RunnerStoreConnections
from winter_fleet.runner.store.wiring import build_host_stores, register_admitted_runners, register_host_stores
from winter_fleet.runner.throttle import wiring as throttle
from winter_fleet.runner.transfer import wiring as transfer
from winter_fleet.runner.usage import wiring as usage
from winter_fleet.tools.invariants import runner_invariants


def test_runner_checker_borrows_engine_and_probe() -> None:
    engine = create_engine("sqlite://")
    disposed = Mock()
    event.listen(engine, "engine_disposed", disposed)
    probe = Mock()
    checker = runner_invariants(engine, process=probe)
    assert checker.process is probe
    assert isinstance(runner_invariants(engine).process, LinuxProcessProbe)
    disposed.assert_not_called()
    with engine.connect() as connection:
        assert connection.execute(text("select 1")).scalar_one() == 1
    engine.dispose()


def test_bundle_exposes_same_audit_and_distinct_record_roles() -> None:
    engine = create_engine("sqlite://")
    stores = build_host_stores(engine, errors=RunnerStoreErrorFactory(get_logger("test")), clock=SystemClock())
    assert stores.workspaces is not stores.subscriptions
    engine.dispose()


def test_registered_roles_resolve_to_bundle_instances_without_owning_engine() -> None:
    engine = create_engine("sqlite://")
    disposed = Mock()
    event.listen(engine, "engine_disposed", disposed)
    clock = SystemClock()
    connections = RunnerStoreConnections(engine, RunnerStoreErrorFactory(get_logger("test")))
    probe = Mock()
    registry = RecordingRegistry()
    for key in (RunnerStoreConnections, IClock, IProcessProbe, Engine, RunnerStoreErrorFactory):
        registry.context(port(key), lifetime=Lifetime.PROCESS)
    refs = register_host_stores(registry)
    admitted = register_admitted_runners(registry)
    auth.register_host_store_ports(registry, refs.jti_cache, refs.sign_in_checks)
    harness.register_host_store_ports(registry, refs.workspace_prompt)
    lifecycle.register_host_store_ports(registry, refs.graph_artifacts, refs.daemon_liveness)
    usage.register_host_store_ports(registry, refs.external_usage, refs.host_lane)
    hub.register_host_store_ports(registry, refs.host_identity, refs.hub_tokens)
    transfer.register_host_store_ports(registry, refs.host_ingests)
    hosting.register_host_store_ports(registry, refs.hosted_runners, refs.runner_audit, admitted, refs.hub_tokens)
    throttle.register_host_store_ports(registry, refs.usage_limits)
    settings.register_host_store_ports(registry, refs.settings, refs.pass_snapshot)
    host_records.register_host_store_ports(registry, refs.workspaces, refs.subscriptions)
    assert duplicate_owners(registry) == []
    assert role_key_violations(registry) == []
    assert default_factory_violations(registry) == []
    owner = build_container(
        registry,
        HOST_LIFETIMES,
        owner="host",
        values=ScopeValues(
            (
                supply(port(RunnerStoreConnections), connections),
                supply(port(IClock), clock),
                supply(port(IProcessProbe), probe),
                supply(port(Engine), engine),
                supply(port(RunnerStoreErrorFactory), RunnerStoreErrorFactory(get_logger("test"))),
            )
        ),
    )
    try:
        bundle = owner.resolver.get(ports.HostStores)
        assert owner.resolver.get(ports.IRunnerAudit) is bundle.runner_audit
        assert owner.resolver.get(host_record_ports.IWriteHostWorkspaceRecords) is bundle.workspaces
        assert owner.resolver.get(host_record_ports.IReadHostWorkspaceRecords) is bundle.workspaces
        assert owner.resolver.get(host_record_ports.IWriteHostSubscriptionRecords) is bundle.subscriptions
        assert owner.resolver.get(host_record_ports.IReadHostSubscriptionRecords) is bundle.subscriptions
        assert bundle.workspaces is not bundle.subscriptions
        for field, role in (
            ("workspace_prompt", ports.IWriteWorkspacePromptRepository),
            ("graph_artifacts", ports.IWriteGraphArtifactRepository),
            ("jti_cache", ports.IJtiCache),
            ("daemon_liveness", ports.IWriteDaemonLivenessRepository),
            ("external_usage", ports.IWriteExternalUsageRepository),
            ("host_lane", ports.IWriteHostLaneRepository),
            ("host_identity", ports.IWriteHostIdentityRepository),
            ("host_ingests", ports.IWriteHostIngestRepository),
            ("hub_tokens", ports.IWriteHubTokenRepository),
            ("hosted_runners", ports.IWriteHostedRunnerRepository),
            ("usage_limits", ports.IWriteSubscriptionUsageLimitRepository),
            ("settings", ports.IWriteHostSettings),
            ("pass_snapshot", ports.IReadHostPassSnapshot),
        ):
            assert owner.resolver.get(role) is getattr(bundle, field)
    finally:
        owner.close()
    disposed.assert_not_called()
    engine.dispose()
    disposed.assert_called_once()
