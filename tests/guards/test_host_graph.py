"""The runner host's registered graph keeps every registration rule; every runner-app route's container dependency
resolves where its route resolves it, and the host-free graph resolves each or refuses it as absent.

Each gate runs over the production graph and over a planted violation it must fail. The host graph is container-only
in every shape: it registers no legacy leaf or bag, and no provider takes the host's or a runner's lifecycle owner."""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast, get_origin

import pytest
from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import Depends, FastAPI

from blizzard.cli.config_inputs import packaged_flag_registry
from blizzard.foundation.clock import ENV_CLOCK, ENV_CLOCK_FENCE, ControlledClock, IClock
from blizzard.foundation.flags import Flags, resolve_flags
from blizzard.foundation.forwarded import TrustedProxies
from blizzard.foundation.registry.interface import Lifetime, Registry, ServiceAbsent
from blizzard.foundation.registry.internal.recording import Kind, RecordingRegistry
from blizzard.foundation.registry.internal.translation import HOST_LIFETIMES
from blizzard.foundation.registry.scopes import OwnedChild
from blizzard.foundation.store.readiness import ReadinessService
from blizzard.foundation.trace_export.settings import TracingSettings
from blizzard.runner.api.app_roles import (
    AppHubClient,
    ArchivedTranscriptClient,
    HostDeclaredSubscriptions,
    HostServedWorkspaces,
    HubProxyClient,
    HubRetryClock,
    ServedRunnerConfig,
    ServedRunnerView,
    SessionSecret,
)
from blizzard.runner.api.federation import FederationSettings
from blizzard.runner.api.hub_proxy import HubProxies
from blizzard.runner.api.wiring import HostRunnerRegistry
from blizzard.runner.app import _SERVED, create_app, create_app_for_export  # pyright: ignore[reportPrivateUsage]
from blizzard.runner.auth.hub_auth_mode import IHubAuthMode
from blizzard.runner.auth.jti_cache import IJtiCache
from blizzard.runner.auth.jwks_cache import IJwksCache
from blizzard.runner.composition import (
    HostReadiness,
    RunnerHarnessAssembly,
    RunnerHarnessKey,
    SpawnerExecutor,
)
from blizzard.runner.config import RunnerConfig
from blizzard.runner.environments.repository import IReadEnvironmentRepository, IReadIdentifiedBindings
from blizzard.runner.environments.workspaces import HostWorkspaces, WorkspaceRegistry
from blizzard.runner.harness.harness_set import HarnessSets
from blizzard.runner.harness.health_cache import IReadHarnessHealth
from blizzard.runner.harness.registry import ICurrentHarnessRegistry, IHarnessKnownRegistry, IHarnessSelfTestRegistry
from blizzard.runner.host_config import BuiltRunner, HostConfig
from blizzard.runner.host_records.ports import IReadHostSubscriptionRecords, IReadHostWorkspaceRecords
from blizzard.runner.host_records_live import HostRecordsReconcile, HostReportSource
from blizzard.runner.host_root import HOST_EAGER, RUNNER_EAGER
from blizzard.runner.host_seeding import HostedRunnerSeeder, StoreHostedRunners
from blizzard.runner.host_settings_reader import HostSettingsInForce, HostSettingsReader
from blizzard.runner.hosting.model import (
    RunnerProcess,
)
from blizzard.runner.hosting.ports import IReadHostedRunnerRepository
from blizzard.runner.hosting.reconcile import (
    HostRunnerReconcile,
    HostRunnerRoster,
    HostRunnerSet,
    RunnerStartFailures,
)
from blizzard.runner.hosting.service import HostedRunnerService
from blizzard.runner.hub.client import IHostFactPusher, IHostHubClient, IHostReporter, ITokenIdentityReader
from blizzard.runner.hub.flags import FlagsHolder
from blizzard.runner.hub.held_token import ICurrentHubToken
from blizzard.runner.hub.host_registration import HostRegistration
from blizzard.runner.hub.identity import ICurrentIdentityVerdict, IIdentityOnContact
from blizzard.runner.hub.internal.host_infrastructure import HostHubTransport
from blizzard.runner.hub.internal.http_hub import HttpHostHubClient
from blizzard.runner.hub.outbound_buffer import IReadOutboundRepository
from blizzard.runner.hub.sealed_tokens import HubTokens
from blizzard.runner.leases.activity import LocalLeaseService
from blizzard.runner.leases.asks import AskService, IReadAskRepository
from blizzard.runner.leases.escalations import IReadEscalationRepository
from blizzard.runner.leases.liveness import LeaseLivenessService
from blizzard.runner.leases.operator_requests import IReadRequeueRepository
from blizzard.runner.leases.session import LeaseSessionService
from blizzard.runner.lifecycle.artifacts import IReadGraphArtifactRepository
from blizzard.runner.lifecycle.env_release import EnvironmentRelease
from blizzard.runner.lifecycle.host_lane_drain import HostLaneDrain
from blizzard.runner.lifecycle.judgement.git_commit_declaration import GitCommitDeclarationService
from blizzard.runner.lifecycle.registration import ISeedRunnerSettings
from blizzard.runner.lifecycle.takeover import TakeoverService
from blizzard.runner.loop.host_tick import HostTick
from blizzard.runner.loop.step_passes import HostPassStepper
from blizzard.runner.loop.wake import WakeSignals
from blizzard.runner.loop_wiring import LoopContextFactory, ResumeMarking, RunnerStepper
from blizzard.runner.operator.attachments import AttachmentService
from blizzard.runner.operator.requeue import RequeueService
from blizzard.runner.public_origins import HubOrigin
from blizzard.runner.selftest.service import SelfTestService
from blizzard.runner.settings.authoring import HostSettingsAuthoring, RunnerSettingsAuthoring
from blizzard.runner.settings_reader import RunnerSettingsReader
from blizzard.runner.status.view import RunnerStatusService
from blizzard.runner.store.internal.host_usage_limit_store import SubscriptionUsageLimitStore
from blizzard.runner.store.internal.pause_store import PauseStore
from blizzard.runner.stores import HostStores, IRunnerBinding
from blizzard.runner.subscriptions.bindings import ISubscriptionBindings
from blizzard.runner.throttle import wiring as throttle
from blizzard.runner.throttle.floor_clear import (
    IRecordSubscriptionFloorClear,
    RunnerFloorClearService,
    SubscriptionFloorClearService,
)
from blizzard.runner.throttle.pause import PauseService
from blizzard.runner.tracing.replay import LeaseTraceReplay, ReplayTracingConfig
from blizzard.runner.tracing.runner_export import RunnerTraceExport, RunnerTraceOptions
from blizzard.runner.tracing.status import LeaseTraceStatusReader
from blizzard.runner.tracing.sweep import LeaseTraceSweep
from blizzard.runner.transcripts.service import TranscriptService
from blizzard.runner.usage.credential_renewal import CredentialRenewalPass, RenewableSubscription
from blizzard.runner.usage.external_usage_sample import (
    ExternalUsageSamplePass,
    SampledSubscription,
)
from blizzard.runner.usage.repository import (
    IReadExternalUsageRepository,
    IReadHostLaneRepository,
    IReadUsageRepository,
    IWriteHostLaneMarkRepository,
)
from tests.support.composed_host import open_host
from tests.support.container_guards import (
    alias_identity_violations,
    bag_dependency_violations,
    default_factory_violations,
    duplicate_owners,
    graph_builds,
    lifetime_violations,
    role_key_violations,
    unbound_connection_takers,
    unclassified_parameters,
)
from tests.support.host_files import host_config_of
from tests.support.host_free_runner import store_less_host_free
from tests.support.recorded_graphs import HOST_SHAPES, HOST_VALUES, host_graph
from tests.support.route_resolution import (
    RouteDependency,
    non_eager_async_dependencies,
    route_dependencies,
    service_bundle_route_violations,
    unanswered_host_free_dependencies,
    unresolved_runner_app_dependencies,
    unserved_runner_dependencies,
)
from tests.support.runner_fakes import make_store

#: The collaborators each runner child owns at runner lifetime, by the kind of their registration.
_RUNNER_LIFETIME: dict[object, Kind] = {
    RunnerTraceOptions: Kind.CONTEXT,
    RunnerTraceExport: Kind.RESOURCE,
    SpawnerExecutor: Kind.RESOURCE,
    TracingSettings: Kind.FACTORY,
    ReplayTracingConfig: Kind.FACTORY,
    RunnerHarnessAssembly: Kind.FACTORY,
    HarnessSets: Kind.RESOURCE,
    RunnerHarnessKey: Kind.FACTORY,
    LeaseTraceSweep | None: Kind.FACTORY,
    LeaseTraceReplay: Kind.FACTORY,
    RunnerSettingsReader | None: Kind.FACTORY,
    ISeedRunnerSettings | None: Kind.FACTORY,
    EnvironmentRelease: Kind.FACTORY,
    LoopContextFactory: Kind.FACTORY,
    RunnerStepper: Kind.RESOURCE,
    ArchivedTranscriptClient: Kind.RESOURCE,
    HubProxyClient: Kind.RESOURCE,
    LocalLeaseService: Kind.FACTORY,
    TranscriptService: Kind.FACTORY,
    RunnerStatusService: Kind.FACTORY,
    TakeoverService: Kind.FACTORY,
    RequeueService: Kind.FACTORY,
    AttachmentService: Kind.FACTORY,
    GitCommitDeclarationService: Kind.FACTORY,
    LeaseTraceStatusReader: Kind.FACTORY,
    RunnerSettingsAuthoring | None: Kind.FACTORY,
    AskService: Kind.FACTORY,
    PauseService: Kind.FACTORY,
    RunnerFloorClearService: Kind.FACTORY,
    LeaseLivenessService: Kind.SERVICE,
    LeaseSessionService: Kind.SERVICE,
    ResumeMarking: Kind.FACTORY,
    RunnerProcess: Kind.FACTORY,
    SelfTestService: Kind.FACTORY,
    PauseService | None: Kind.OPTIONAL,
    RunnerFloorClearService | None: Kind.OPTIONAL,
    IHarnessKnownRegistry: Kind.FACTORY,
    ICurrentHarnessRegistry: Kind.FACTORY,
    IHarnessSelfTestRegistry: Kind.FACTORY,
    IReadHarnessHealth: Kind.FACTORY,
}


#: The runner-lifetime services the served app's host root registers beside its app edges, by registration kind.
_RUNNER_APP_EDGES: dict[object, Kind] = {
    ServedRunnerConfig: Kind.FACTORY,
    ServedRunnerConfig | None: Kind.OPTIONAL,
    HubProxyClient | None: Kind.FACTORY,
    IIdentityOnContact: Kind.FACTORY,
    IIdentityOnContact | None: Kind.OPTIONAL,
    ITokenIdentityReader: Kind.FACTORY,
    ITokenIdentityReader | None: Kind.OPTIONAL,
    ICurrentHubToken: Kind.FACTORY,
    ICurrentHubToken | None: Kind.OPTIONAL,
    HubProxies: Kind.FACTORY,
    ICurrentIdentityVerdict | None: Kind.FACTORY,
    RunnerStatusService | None: Kind.FACTORY,
    IReadEnvironmentRepository | None: Kind.FACTORY,
    ServedRunnerView: Kind.FACTORY,
    AskService | None: Kind.FACTORY,
    LeaseLivenessService | None: Kind.FACTORY,
    LeaseSessionService | None: Kind.FACTORY,
    IReadAskRepository | None: Kind.FACTORY,
}


#: The host-lifetime services the served app's host root registers beside its app services, by registration kind.
_HOST_APP_EDGES: dict[object, Kind] = {
    ControlledClock: Kind.FACTORY,
    ReadinessService | None: Kind.OPTIONAL,
    HostServedWorkspaces: Kind.FACTORY,
    HostDeclaredSubscriptions: Kind.FACTORY,
    HubTokens | None: Kind.FACTORY,
    IReadHostLaneRepository | None: Kind.FACTORY,
    IReadHostWorkspaceRecords | None: Kind.FACTORY,
    IReadHostSubscriptionRecords | None: Kind.FACTORY,
    IReadExternalUsageRepository | None: Kind.FACTORY,
    IReadHostedRunnerRepository | None: Kind.FACTORY,
    IReadGraphArtifactRepository | None: Kind.FACTORY,
}


#: The app-level services every graph an app serves from holds at the process lifetime.
_APP_SERVICES: tuple[object, ...] = (
    AppHubClient,
    HubRetryClock,
    HostRunnerRegistry,
    IHubAuthMode,
    IJwksCache,
    TrustedProxies,
    HubOrigin,
    SessionSecret,
    FederationSettings | None,
    IJtiCache | None,
)


def _runner_lifetime_inventory(registry: RecordingRegistry) -> dict[object, list[tuple[Kind, Lifetime | None]]]:
    return {
        key: [(entry.kind, entry.lifetime) for entry in registry.entries if entry.key == key]
        for key in _RUNNER_LIFETIME
    }


def _host(*, registered: bool = False, settings_in_force: bool = False, store_hosts: bool = False) -> RecordingRegistry:
    """The production host graph in one shape, recorded in a registry a planted violation can add to."""
    return host_graph(registered=registered, settings_in_force=settings_in_force, store_hosts=store_hosts)


class _Unregistered:
    pass


class _NeedsUnregistered:
    def __init__(self, missing: _Unregistered) -> None:
        self.missing = missing


class _Defaulted:
    def __init__(self, clears: IRecordSubscriptionFloorClear, limit: int = 3) -> None:
        self.clears = clears
        self.limit = limit


def _declares_nothing(registry: Registry) -> None:
    del registry


def _second_floor_clear(clears: IRecordSubscriptionFloorClear) -> SubscriptionFloorClearService:
    raise NotImplementedError


def _second_usage_limit_store(clock: IClock) -> SubscriptionUsageLimitStore:
    raise NotImplementedError


@pytest.mark.parametrize("store_hosts", [False, True])
@pytest.mark.parametrize("settings_in_force", [False, True])
@pytest.mark.parametrize("registered", [False, True])
def test_production_host_graph_inventory_and_validation(
    registered: bool, settings_in_force: bool, store_hosts: bool
) -> None:
    registry = _host(registered=registered, settings_in_force=settings_in_force, store_hosts=store_hosts)
    assert graph_builds(registry, HOST_LIFETIMES, HOST_VALUES) == []
    assert duplicate_owners(registry) == []
    assert lifetime_violations(registry, HOST_LIFETIMES) == []
    assert role_key_violations(registry) == []
    assert default_factory_violations(registry) == []
    assert alias_identity_violations(registry) == []
    assert unbound_connection_takers(registry) == []
    assert [entry.lifetime for entry in registry.entries if entry.key is HostConfig] == [Lifetime.PROCESS]
    assert [entry.kind for entry in registry.entries if entry.key is HostSettingsReader] == [Kind.FACTORY]
    assert [entry.kind for entry in registry.entries if entry.key is WakeSignals] == [Kind.SERVICE]
    expected = Kind.FACTORY if settings_in_force else Kind.ABSENT
    for key in (HostSettingsInForce, HostSettingsAuthoring, HostRecordsReconcile):
        assert [entry.kind for entry in registry.entries if entry.key is key] == [expected]
    for key in (HostWorkspaces, HostReportSource):
        assert [(entry.kind, entry.lifetime) for entry in registry.entries if entry.key is key] == [
            (Kind.FACTORY, Lifetime.PROCESS)
        ]
    assert len([entry for entry in registry.entries if entry.key is ISubscriptionBindings]) == 1
    assert [entry.kind for entry in registry.entries if get_origin(entry.key) is HostRunnerReconcile] == [
        Kind.FACTORY if store_hosts else Kind.ABSENT
    ]
    assert [entry.kind for entry in registry.entries if entry.key is HostedRunnerService] == [
        Kind.FACTORY if registered else Kind.ABSENT
    ]
    for key in (HostedRunnerSeeder, StoreHostedRunners, RunnerStartFailures, HostPassStepper, *_APP_SERVICES):
        assert [entry.lifetime for entry in registry.entries if entry.key == key] == [Lifetime.PROCESS]
    rebuilt = (
        WorkspaceRegistry,
        HostTick,
        SampledSubscription,
        RenewableSubscription,
        ExternalUsageSamplePass,
        CredentialRenewalPass,
    )
    assert not any(entry.key in rebuilt for entry in registry.entries)
    for key in (HostRunnerSet[Any, Any, Any], HostReadiness):
        assert [(entry.kind, entry.lifetime) for entry in registry.entries if entry.key == key] == [
            (Kind.FACTORY, Lifetime.PROCESS)
        ]
    assert [(entry.kind, entry.lifetime) for entry in registry.entries if entry.key is HostRunnerRoster] == [
        (Kind.CONTEXT, Lifetime.PROCESS)
    ]
    switched: dict[object, Kind] = {
        HostHubTransport: Kind.RESOURCE,
        IHostHubClient: Kind.ALIAS,
        IHostReporter: Kind.ALIAS,
        IHostFactPusher: Kind.ALIAS,
        HostRegistration: Kind.FACTORY,
        HostLaneDrain: Kind.SERVICE,
    }
    assert {key: [entry.kind for entry in registry.entries if entry.key is key] for key in switched} == {
        key: [kind if registered else Kind.ABSENT] for key, kind in switched.items()
    }
    for key in (HostHubTransport | None, IHostHubClient | None, HostRegistration | None, HostLaneDrain | None):
        assert [entry.kind for entry in registry.entries if entry.key == key] == [Kind.OPTIONAL]
    assert not any(entry.key == HttpHostHubClient | None for entry in registry.entries)
    for key in (ReadinessService, IWriteHostLaneMarkRepository):
        assert [entry.kind for entry in registry.entries if entry.key is key] == [Kind.ALIAS]
    assert _runner_lifetime_inventory(registry) == {
        key: [(kind, Lifetime.RUNNER)] for key, kind in _RUNNER_LIFETIME.items()
    }
    assert {
        key: [(entry.kind, entry.lifetime) for entry in registry.entries if entry.key == key]
        for key in _RUNNER_APP_EDGES
    } == {key: [(kind, Lifetime.RUNNER)] for key, kind in _RUNNER_APP_EDGES.items()}
    assert {
        key: [(entry.kind, entry.lifetime) for entry in registry.entries if entry.key == key] for key in _HOST_APP_EDGES
    } == {key: [(kind, Lifetime.PROCESS)] for key, kind in _HOST_APP_EDGES.items()}


def test_the_host_graph_gate_fails_a_planted_unresolvable_dependency() -> None:
    registry = _host()
    registry.service(_NeedsUnregistered, lifetime=Lifetime.PROCESS)
    assert len(graph_builds(registry, HOST_LIFETIMES, HOST_VALUES)) == 1


def test_the_host_graph_gate_fails_a_planted_second_owner_and_role_key() -> None:
    registry = _host()
    registry.factory(_second_floor_clear, lifetime=Lifetime.PROCESS)
    assert duplicate_owners(registry) == ["SubscriptionFloorClearService has 2 owners"]
    assert role_key_violations(registry) == ["SubscriptionFloorClearService is the key of 2 registrations"]


def test_the_host_graph_gate_fails_a_planted_alias_onto_a_doubled_owner() -> None:
    registry = _host()
    registry.factory(_second_usage_limit_store, lifetime=Lifetime.PROCESS)
    assert (
        "alias IRecordSubscriptionFloorClear targets SubscriptionUsageLimitStore, which has 2 owners"
        in alias_identity_violations(registry)
    )


def test_the_host_graph_gate_fails_a_planted_off_path_lifetime_and_default() -> None:
    registry = _host()
    registry.service(_Unregistered, lifetime=Lifetime.TENANT)
    registry.service(_Defaulted, lifetime=Lifetime.PROCESS)
    assert len(lifetime_violations(registry, HOST_LIFETIMES)) == 1
    assert default_factory_violations(registry) == ["_Defaulted parameter 'limit' has a default"]


def test_the_host_graph_gate_fails_a_planted_runner_adapter_over_the_unbound_connections() -> None:
    registry = _host()
    registry.service(PauseStore, lifetime=Lifetime.RUNNER)
    assert unbound_connection_takers(registry) == [
        "PauseStore parameter 'store' takes the unbound RunnerStoreConnections"
    ]


@pytest.fixture(scope="module")
def _host_routes() -> list[RouteDependency]:
    return route_dependencies(create_app_for_export(packaged_flag_registry()))


def test_no_host_route_takes_a_bag_a_locator_or_a_lifecycle_owner(_host_routes: list[RouteDependency]) -> None:
    assert bag_dependency_violations((each.route, each.dependency) for each in _host_routes) == []


def test_every_host_routes_container_dependency_is_a_host_key_or_classified(
    _host_routes: list[RouteDependency],
) -> None:
    registry = _host(registered=True, settings_in_force=True, store_hosts=True)
    assert unclassified_parameters(registry, ((each.route, each.dependency) for each in _host_routes)) == []


def test_no_host_route_or_gate_dependency_hands_a_bag_of_services() -> None:
    keys = {entry.key for graph in HOST_SHAPES for entry in graph.record().entries}
    assert service_bundle_route_violations(create_app_for_export(packaged_flag_registry()), keys) == []


@dataclasses.dataclass(frozen=True)
class _PlantedBag:
    clock: IClock
    auth: IHubAuthMode


def _plain_bag() -> _PlantedBag:
    raise NotImplementedError


def _plain_tuple() -> tuple[IClock, IHubAuthMode | None]:
    raise NotImplementedError


@inject_sync
def _resolved_bag(clock: FromDishka[IClock], auth: FromDishka[IHubAuthMode]) -> _PlantedBag:
    return _PlantedBag(clock, auth)


def test_the_service_bundle_route_gate_fails_a_planted_plain_dependency_handing_a_bag() -> None:
    app = FastAPI()

    @app.get("/api/host/planted", dependencies=[Depends(_plain_tuple)])
    def planted(bag: Any = Depends(_plain_bag), resolved: Any = Depends(_resolved_bag)) -> None:
        del bag, resolved

    assert service_bundle_route_violations(app, {IClock, IHubAuthMode}) == [
        "GET /api/host/planted: _plain_bag hands a bag of services",
        "GET /api/host/planted: _plain_tuple hands a bag of services",
    ]


#: The runner the walked host root serves.
_WALKED = "rn_walked"


@dataclasses.dataclass(frozen=True)
class _Served:
    """A served host root's process scope and the child of the one runner it serves."""

    process: OwnedChild
    runner: OwnedChild


@pytest.fixture
def _served(tmp_path: Path) -> Iterator[_Served]:
    config = RunnerConfig(root=tmp_path, db_url=f"sqlite:///{tmp_path / 'runner.db'}")
    make_store(config.db_url)
    opened = open_host(host_config_of(config), (BuiltRunner(_WALKED, dataclasses.replace(config, runner_id=_WALKED)),))
    try:
        (child,) = opened.children
        yield _Served(opened.root.owner, child)
    finally:
        opened.close()


_SETTINGS_AND_WORKSPACE_ROUTES = {
    *(f"{method} /runners/{{runner_id}}/api/settings" for method in ("GET", "PATCH")),
    "GET /runners/{runner_id}/api/settings/changes",
    "GET /api/host/settings",
    "PATCH /api/host/settings",
    "GET /api/host/settings/changes",
    "POST /api/host/settings/apply",
    "GET /api/host/settings/export",
    *(f"{method} /api/host/workspaces/{{workspace_id}}/prompt" for method in ("GET", "PUT", "DELETE")),
}


def test_every_runner_app_routes_container_dependencies_resolve_where_the_route_runs(
    _host_routes: list[RouteDependency], _served: _Served
) -> None:
    assert {(each.route, each.dependency) for each in _host_routes} >= {
        ("POST /api/host/subscriptions/{slug}/floor/clear", SubscriptionFloorClearService),
        ("GET /runners/{runner_id}/api/chunks/{chunk_id}/usage", IReadUsageRepository),
        ("GET /runners/{runner_id}/api/chunks/{chunk_id}/usage", cast("type[Any]", IRunnerBinding | None)),
    }
    assert {each.route for each in _host_routes} >= _SETTINGS_AND_WORKSPACE_ROUTES
    assert unresolved_runner_app_dependencies(_host_routes, _served.process, _served.runner) == []


def test_the_runner_app_gate_fails_a_planted_runner_route_its_child_cannot_resolve(_served: _Served) -> None:
    planted = [
        RouteDependency("GET /runners/{runner_id}/api/planted", tenant=False, dependency=_Unregistered),
        RouteDependency("GET /runners/{runner_id}/api/host-only", tenant=False, dependency=HostWorkspaces),
        RouteDependency("GET /api/host/planted", tenant=False, dependency=_Unregistered),
        RouteDependency("GET /api/host/usage", tenant=False, dependency=IReadUsageRepository),
    ]
    assert unresolved_runner_app_dependencies(planted, _served.process, _served.runner) == [
        "GET /runners/{runner_id}/api/planted: _Unregistered in the runner: NoFactoryError",
        "GET /api/host/planted: _Unregistered in the process: NoFactoryError",
        "GET /api/host/usage: IReadUsageRepository in the process: NoFactoryError",
    ]


def test_every_runner_route_dependency_is_wired_with_the_runner(_host_routes: list[RouteDependency]) -> None:
    assert unserved_runner_dependencies(_host_routes, _SERVED) == []


def test_the_served_gate_fails_a_planted_runner_route_dependency_outside_the_served_keys() -> None:
    planted = [
        RouteDependency("GET /runners/{runner_id}/api/planted", tenant=False, dependency=_Unregistered),
        RouteDependency("GET /runners/{runner_id}/api/served", tenant=False, dependency=LocalLeaseService),
        RouteDependency("GET /api/host/planted", tenant=False, dependency=_Unregistered),
    ]
    assert unserved_runner_dependencies(planted, _SERVED) == [
        "GET /runners/{runner_id}/api/planted: _Unregistered is not wired with the runner"
    ]


def _fenced_clock_routes() -> list[RouteDependency]:
    """The clock routes' container dependencies, from an app over a controlled clock: the export app mounts none."""
    app = create_app(RunnerConfig(root=Path("."), db_url="sqlite://"), clock=ControlledClock(_FENCED_AT), flags=_FLAGS)
    try:
        return [each for each in route_dependencies(app) if each.route.split(" ")[1] == "/api/host/clock"]
    finally:
        app.state.host_free.close()


_FENCED_AT = datetime(2026, 7, 1, 12, 0, tzinfo=UTC)
_FLAGS = resolve_flags(packaged_flag_registry(), "runner", {}).flags


def test_a_fenced_apps_clock_routes_resolve_on_a_host_root_over_a_controlled_clock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    routes = _fenced_clock_routes()
    assert {each.route for each in routes} == {"GET /api/host/clock", "POST /api/host/clock"}
    monkeypatch.setenv(ENV_CLOCK, "controlled")
    monkeypatch.setenv(ENV_CLOCK_FENCE, "1")
    config = RunnerConfig(root=tmp_path, db_url=f"sqlite:///{tmp_path / 'runner.db'}")
    make_store(config.db_url)
    opened = open_host(host_config_of(config), (BuiltRunner(_WALKED, dataclasses.replace(config, runner_id=_WALKED)),))
    try:
        (child,) = opened.children
        assert unresolved_runner_app_dependencies(routes, opened.root.owner, child) == []
    finally:
        opened.close()


def test_a_fenced_apps_clock_routes_resolve_on_its_host_free_graph_and_refuse_as_absent_on_another(
    _host_free: _Served,
) -> None:
    routes = _fenced_clock_routes()
    app = create_app(RunnerConfig(root=Path("."), db_url="sqlite://"), clock=ControlledClock(_FENCED_AT), flags=_FLAGS)
    host_free: OwnedChild = app.state.host_free
    try:
        for each in routes:
            assert isinstance(host_free.resolver.get(each.dependency), ControlledClock)
    finally:
        host_free.close()
    assert unanswered_host_free_dependencies(routes, _host_free.process, _host_free.runner) == []
    with pytest.raises(ServiceAbsent) as refused:
        _host_free.process.resolver.get(ControlledClock)
    assert refused.value.label == "controlled clock"


def test_every_async_routes_container_dependency_is_built_eagerly(_host_routes: list[RouteDependency]) -> None:
    assert non_eager_async_dependencies(_host_routes, HOST_EAGER) == []


def test_the_async_gate_fails_a_planted_async_route_taking_a_non_eager_service() -> None:
    app = FastAPI()

    @app.post("/api/host/planted")
    @inject_sync
    async def planted(clears: FromDishka[SubscriptionFloorClearService], stores: FromDishka[HostStores]) -> None:
        del clears, stores

    found = route_dependencies(app)
    assert [each.asynchronous for each in found] == [True, True]
    assert non_eager_async_dependencies(found, HOST_EAGER) == [
        "POST /api/host/planted: SubscriptionFloorClearService is not built eagerly"
    ]


@pytest.fixture
def _host_free() -> Iterator[_Served]:
    with store_less_host_free() as (host_free, child):
        yield _Served(host_free, child)


def test_the_host_free_graph_resolves_or_refuses_as_absent_every_routes_dependency(
    _host_routes: list[RouteDependency], _host_free: _Served
) -> None:
    assert unanswered_host_free_dependencies(_host_routes, _host_free.process, _host_free.runner) == []


def test_the_host_free_graph_holds_every_app_service(_host_free: _Served) -> None:
    for key in _APP_SERVICES:
        _host_free.process.resolver.get(key)


def test_current_harness_snapshot_is_eager_for_opened_and_served_runners() -> None:
    assert ICurrentHarnessRegistry in RUNNER_EAGER
    assert ICurrentHarnessRegistry in _SERVED


def test_a_store_less_host_free_runner_holds_its_hub_channels_and_its_own_config(_host_free: _Served) -> None:
    assert isinstance(_host_free.runner.resolver.get(HubProxies), HubProxies)
    config = _host_free.runner.resolver.get(cast("type[Any]", ServedRunnerConfig | None))
    assert config is _host_free.runner.resolver.get(ServedRunnerConfig)
    assert config.config is _host_free.process.resolver.get(RunnerConfig)


def test_a_store_less_host_free_runner_lends_its_flags_and_refuses_its_runner_services(
    _host_free: _Served,
) -> None:
    runner = _host_free.runner.resolver
    assert runner.get(FlagsHolder).current() is _host_free.process.resolver.get(Flags)
    for optional in (PauseService, RunnerFloorClearService):
        assert runner.get(cast("type[Any]", optional | None)) is None
    assert isinstance(runner.get(SelfTestService), SelfTestService)
    assert runner.get(IHarnessKnownRegistry).known_harnesses == ()
    assert runner.get(IHarnessSelfTestRegistry) is runner.get(IHarnessKnownRegistry)
    refused: dict[object, str] = {}
    for key in (
        TakeoverService,
        RequeueService,
        IReadHarnessHealth,
        IReadIdentifiedBindings,
        ICurrentHarnessRegistry,
        IReadAskRepository,
        IReadRequeueRepository,
        IReadEscalationRepository,
        IReadOutboundRepository,
    ):
        with pytest.raises(ServiceAbsent) as absent:
            runner.get(key)
        refused[key] = absent.value.label
    assert refused == {
        TakeoverService: "takeover service",
        RequeueService: "requeue service",
        IReadHarnessHealth: "harness health cache",
        IReadIdentifiedBindings: "runner store",
        ICurrentHarnessRegistry: "harness health cache",
        IReadAskRepository: "runner store",
        IReadRequeueRepository: "runner store",
        IReadEscalationRepository: "runner store",
        IReadOutboundRepository: "runner store",
    }


def test_the_host_free_graph_without_a_host_stepper_refuses_it_by_name(_host_free: _Served) -> None:
    with pytest.raises(ServiceAbsent) as refused:
        _host_free.process.resolver.get(HostPassStepper)
    assert refused.value.label == "host stepper"


def test_the_host_free_gate_fails_an_area_that_declares_nothing_absent(
    _host_routes: list[RouteDependency], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(throttle, "register_absent", _declares_nothing)
    with store_less_host_free() as (host_free, child):
        assert unanswered_host_free_dependencies(_host_routes, host_free, child) == [
            "POST /api/host/subscriptions/{slug}/floor/clear: SubscriptionFloorClearService is not absent: "
            "NoFactoryError"
        ]


def test_the_host_free_gate_fails_a_planted_runner_route_the_child_lacks(_host_free: _Served) -> None:
    planted = [
        RouteDependency("GET /runners/{runner_id}/api/planted", tenant=False, dependency=_Unregistered),
        RouteDependency("GET /runners/{runner_id}/api/usage", tenant=False, dependency=IReadUsageRepository),
    ]
    assert unanswered_host_free_dependencies(planted, _host_free.process, _host_free.runner) == [
        "GET /runners/{runner_id}/api/planted: _Unregistered is not absent: NoFactoryError"
    ]


def test_the_host_route_walk_finds_a_container_dependency_on_a_planted_route() -> None:
    app = FastAPI()

    @app.post("/planted")
    @inject_sync
    def planted(clears: FromDishka[SubscriptionFloorClearService]) -> None:
        del clears

    assert route_dependencies(app) == [
        RouteDependency("POST /planted", tenant=False, dependency=SubscriptionFloorClearService)
    ]
