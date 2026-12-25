"""The hub's whole registered graph, store-backed and store-free, validates and keeps every registration rule.

Each gate runs over the real hub registration and over that registration with a planted violation it must fail."""

from __future__ import annotations

import shutil
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, FastAPI
from sqlalchemy import Engine

from tests.support.config_inputs import VERSION_WINDOW
from tests.support.container_guards import (
    alias_identity_violations,
    bag_dependency_violations,
    default_factory_violations,
    duplicate_owners,
    graph_builds,
    lifetime_violations,
    role_key_violations,
    typed_accessor_violations,
    unclassified_parameters,
)
from tests.support.recorded_graphs import HUB_SHAPE_SWITCHES, HUB_SHAPES
from tests.support.route_resolution import (
    RouteDependency,
    route_dependencies,
    service_bundle_route_violations,
    unresolved_route_dependencies,
)
from tests.support.scaffolding import InMemoryTraceExporter, hub_migration_prototype
from winter_fleet import __version__
from winter_fleet.cli.config_inputs import packaged_flag_registry
from winter_fleet.foundation.clock import IClock, SystemClock
from winter_fleet.foundation.flags import FlagRegistry
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.platform_tracing.handle import DisabledPlatformTracing, IPlatformTracing
from winter_fleet.foundation.registry.interface import Lifetime, ServiceAbsent, port
from winter_fleet.foundation.registry.internal.recording import Kind, RecordingRegistry
from winter_fleet.foundation.registry.internal.translation import HUB_LIFETIMES, build_container
from winter_fleet.foundation.registry.scopes import OwnedChild, Resolver, ScopeValues, supply
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.foundation.store.readiness import ReadinessService
from winter_fleet.foundation.trace_export.exporter import ITraceExporter
from winter_fleet.foundation.trace_export.settings import TracingSettings
from winter_fleet.hub.api.auth import MachineCredentials
from winter_fleet.hub.api.auth_session import tenant_bound
from winter_fleet.hub.api.chunk_frames import ChunkFrameLoader
from winter_fleet.hub.api.version_window import HubVersionWindow
from winter_fleet.hub.app import create_app_for_export
from winter_fleet.hub.auth.grants import IReadTenantGrants
from winter_fleet.hub.auth.hub_admins import HubAdministrators
from winter_fleet.hub.auth.internal.membership_repository import MembershipRepository
from winter_fleet.hub.auth.invitations import InvitationService
from winter_fleet.hub.auth.memberships import IReadMembershipRepository, TenantMembers
from winter_fleet.hub.auth.oauth.registry import IOAuthProviderRegistry
from winter_fleet.hub.auth.service import AuthService
from winter_fleet.hub.auth.sessions import IReadSessionRepository
from winter_fleet.hub.auth.sign_in import SignIn
from winter_fleet.hub.auth.signing import SigningKeyService
from winter_fleet.hub.auth.wiring import BorrowedOAuthClient
from winter_fleet.hub.composition import build_hub_settings
from winter_fleet.hub.config import HubConfig
from winter_fleet.hub.config_keys import HUB_REGISTRY
from winter_fleet.hub.delivery.action_registry import SHIPPED_ACTIONS, HubActions
from winter_fleet.hub.domain.cadence.sweep import TenantCadences
from winter_fleet.hub.domain.chunk.live_reads import LiveHolderReads, OpenEscalationReads
from winter_fleet.hub.domain.chunk.ports.events import IReadChunkEventsRepository
from winter_fleet.hub.domain.chunk.ports.route import IReadChunkRouteRepository
from winter_fleet.hub.domain.chunk.ports.usage import IReadChunkUsageRepository
from winter_fleet.hub.domain.config.authoring import ConfigAuthoring
from winter_fleet.hub.domain.config.changes import IReadConfigChanges
from winter_fleet.hub.domain.config.credentials import IReadCredentialRepository
from winter_fleet.hub.domain.config.repositories import IReadRepositoryRecordRepository
from winter_fleet.hub.domain.config.secrets import ISecretCatalog
from winter_fleet.hub.domain.config_apply.service import ConfigApplication
from winter_fleet.hub.domain.execution.fleet import FleetService
from winter_fleet.hub.domain.execution.host_facts import HostFactIngestService
from winter_fleet.hub.domain.execution.host_retirement import HostRetirementService
from winter_fleet.hub.domain.garden.findings.model import FindingExitService, IReadFindingRepository
from winter_fleet.hub.domain.graph.authoring import DefaultGraphService
from winter_fleet.hub.domain.observability.analytics.derivation import EventDerivationService, TenantEventDerivations
from winter_fleet.hub.domain.observability.analytics.operational import IReadOperationalAnalytics
from winter_fleet.hub.domain.observability.analytics.queries import IReadAnalyticsEventQueries
from winter_fleet.hub.domain.observability.egress.backfill import EgressBackfill
from winter_fleet.hub.domain.observability.egress.boot import EgressBoot, EgressPathKey
from winter_fleet.hub.domain.observability.egress.config import EgressConfig
from winter_fleet.hub.domain.observability.egress.reset import EgressReset
from winter_fleet.hub.domain.observability.egress.status import EgressStatusReader
from winter_fleet.hub.domain.observability.env_timeline import EnvTimelineReading
from winter_fleet.hub.domain.observability.forge_status import TenantAnnotations
from winter_fleet.hub.domain.observability.hub_events import IReadHubEventLog
from winter_fleet.hub.domain.observability.invariants import HubInvariantCheck
from winter_fleet.hub.domain.observability.tracing.replay import TraceReplay
from winter_fleet.hub.domain.observability.tracing.repository import StepHydrations
from winter_fleet.hub.domain.observability.tracing.status import TraceStatusReader
from winter_fleet.hub.domain.observability.transcripts import IReadTranscriptSegments, TranscriptIngestService
from winter_fleet.hub.domain.projects.authoring import ProjectAuthoring
from winter_fleet.hub.domain.projects.model import IReadProjectRepository
from winter_fleet.hub.domain.runners.enrollment import RunnerEnrollmentService
from winter_fleet.hub.domain.runners.host_enrollment import HostEnrollmentService
from winter_fleet.hub.domain.runners.host_report import HostReportService
from winter_fleet.hub.domain.runners.marks import MarkIconUploads
from winter_fleet.hub.domain.runners.registration import IReadRunnerRegistry
from winter_fleet.hub.domain.tenancy.teardown import ClosedTenantForgetting
from winter_fleet.hub.domain.urgency.services import UrgencyReading
from winter_fleet.hub.domain.work_items.closure import CloseIntentDrainers
from winter_fleet.hub.events.broker import EventBroker
from winter_fleet.hub.forge.budget import ForgeBudgets
from winter_fleet.hub.forge.readiness import CredentialReadiness
from winter_fleet.hub.graph_sync import GraphReconciliations
from winter_fleet.hub.graphs import PACKAGED as GRAPHS_PACKAGED
from winter_fleet.hub.graphs import PackagedGraphs
from winter_fleet.hub.open_tenants import OpenTenants
from winter_fleet.hub.process_root import HubProcess, registered
from winter_fleet.hub.scopes.environ import HubEnviron
from winter_fleet.hub.settings.footing import HubSettingsFooting
from winter_fleet.hub.settings.graph import HubSettingsGraph
from winter_fleet.hub.settings.service import HubSettingsAuthoring
from winter_fleet.hub.store.errors import HubStoreConnections, HubStoreErrorFactory
from winter_fleet.hub.store.internal.hub_scoped_reads import HubScopedReads
from winter_fleet.hub.system_artifacts import PACKAGED as SYSTEM_ARTIFACTS_PACKAGED
from winter_fleet.hub.system_artifacts import PackagedSystemArtifacts
from winter_fleet.hub.work_sources.source import IWorkSourceRegistry


def _hub(
    *,
    store_backed: bool,
    settings: bool = False,
    versions: bool = False,
    trace_export: bool = False,
    egress_export: bool = False,
    controlled_clock: bool = False,
) -> RecordingRegistry:
    return registered(
        store_backed=store_backed,
        settings=settings,
        versions=versions,
        trace_export=trace_export,
        egress_export=egress_export,
        controlled_clock=controlled_clock,
    )


class _Unregistered:
    pass


class _NeedsUnregistered:
    def __init__(self, missing: _Unregistered) -> None:
        self.missing = missing


class _Defaulted:
    def __init__(self, reads: HubScopedReads, limit: int = 3) -> None:
        self.reads = reads
        self.limit = limit


def _second_open_tenants(reads: HubScopedReads) -> OpenTenants:
    return OpenTenants(reads.tenants.open_tenants)


def _second_memberships(connections: HubStoreConnections) -> MembershipRepository:
    return MembershipRepository(connections)


_EVERY_GRAPH = pytest.mark.parametrize(
    ("store_backed", "settings", "versions", "exports", "controlled"),
    list(HUB_SHAPE_SWITCHES.values()),
    ids=list(HUB_SHAPE_SWITCHES),
)


@_EVERY_GRAPH
def test_the_hub_graph_builds_and_keeps_every_registration_rule(
    store_backed: bool, settings: bool, versions: bool, exports: bool, controlled: bool
) -> None:
    registry = _hub(
        store_backed=store_backed,
        settings=settings,
        versions=versions,
        trace_export=exports,
        egress_export=exports,
        controlled_clock=controlled,
    )
    assert graph_builds(registry, HUB_LIFETIMES, ScopeValues()) == []
    assert duplicate_owners(registry) == []
    assert lifetime_violations(registry, HUB_LIFETIMES) == []
    assert alias_identity_violations(registry) == []
    assert role_key_violations(registry) == []
    assert default_factory_violations(registry) == []


@_EVERY_GRAPH
def test_the_hub_graph_declares_no_generic_resolver_parameter(
    store_backed: bool, settings: bool, versions: bool, exports: bool, controlled: bool
) -> None:
    registry = _hub(
        store_backed=store_backed,
        settings=settings,
        versions=versions,
        trace_export=exports,
        egress_export=exports,
        controlled_clock=controlled,
    )
    assert typed_accessor_violations(registry) == []


@pytest.mark.parametrize("store_backed", [True, False], ids=["store-backed", "store-free"])
def test_the_hub_graph_gate_fails_a_planted_unresolvable_dependency(store_backed: bool) -> None:
    registry = _hub(store_backed=store_backed)
    registry.service(_NeedsUnregistered, lifetime=Lifetime.TENANT)
    assert len(graph_builds(registry, HUB_LIFETIMES, ScopeValues())) == 1


def test_the_hub_graph_gate_fails_a_planted_second_owner_and_role_key() -> None:
    registry = _hub(store_backed=True)
    registry.factory(_second_open_tenants, lifetime=Lifetime.PROCESS)
    assert duplicate_owners(registry) == ["OpenTenants has 2 owners"]
    assert role_key_violations(registry) == ["OpenTenants is the key of 2 registrations"]


def test_the_hub_graph_gate_fails_a_planted_alias_onto_a_doubled_owner() -> None:
    registry = _hub(store_backed=True)
    registry.factory(_second_memberships, lifetime=Lifetime.PROCESS)
    assert alias_identity_violations(registry) == [
        "alias IReadMembershipRepository targets MembershipRepository, which has 2 owners"
    ]


def test_the_hub_graph_gate_fails_a_planted_off_path_lifetime_and_default() -> None:
    registry = _hub(store_backed=True)
    registry.service(_Unregistered, lifetime=Lifetime.RUNNER)
    registry.service(_Defaulted, lifetime=Lifetime.PROCESS)
    assert len(lifetime_violations(registry, HUB_LIFETIMES)) == 1
    assert default_factory_violations(registry) == ["_Defaulted parameter 'limit' has a default"]


@pytest.fixture(scope="module")
def _hub_routes() -> list[RouteDependency]:
    return route_dependencies(create_app_for_export(packaged_flag_registry()))


def test_no_route_takes_a_bag_a_locator_or_a_lifecycle_owner(_hub_routes: list[RouteDependency]) -> None:
    assert bag_dependency_violations((each.route, each.dependency) for each in _hub_routes) == []


def test_no_route_or_gate_dependency_hands_a_bag_of_services() -> None:
    keys = {entry.key for graph in HUB_SHAPES for entry in graph.record().entries}
    assert service_bundle_route_violations(create_app_for_export(packaged_flag_registry()), keys) == []


def test_every_routes_container_dependency_is_a_store_backed_key_or_classified(
    _hub_routes: list[RouteDependency],
) -> None:
    store_backed = HUB_SHAPES[0].record()
    assert unclassified_parameters(store_backed, ((each.route, each.dependency) for each in _hub_routes)) == []


@pytest.fixture(params=[False, True], ids=["exports-off", "exports-on"])
def _process(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[OwnedChild]:
    # The egress backfill reads the live config as it is built, so the settings graph reads a migrated store.
    shutil.copyfile(hub_migration_prototype(), tmp_path / "hub.db")
    engine = create_engine_from_url(f"sqlite:///{tmp_path / 'hub.db'}")
    connections = HubStoreConnections(engine, HubStoreErrorFactory(get_logger("test")))
    clock = SystemClock()
    footing = HubSettingsFooting(Path(), None, None, False, FlagRegistry(), False, HUB_REGISTRY, {})
    exports: bool = request.param
    exporting = (supply(port(ITraceExporter), InMemoryTraceExporter()),) if exports else ()
    boot = EgressBoot(EgressConfig(directory=tmp_path), EgressPathKey()) if exports else EgressBoot.off()
    owner = build_container(
        _hub(store_backed=True, settings=True, versions=True, trace_export=exports, egress_export=exports),
        HUB_LIFETIMES,
        owner="guard",
        values=ScopeValues(
            (
                supply(port(HubStoreConnections), connections),
                supply(port(Engine), engine),
                supply(port(IClock), clock),
                supply(port(HubSettingsGraph), build_hub_settings(connections, clock, footing)),
                supply(port(HubConfig), HubConfig(root=Path(), db_url="sqlite://")),
                supply(port(IPlatformTracing), DisabledPlatformTracing()),
                supply(port(HubEnviron), HubEnviron({})),
                supply(port(BorrowedOAuthClient), BorrowedOAuthClient(None)),
                supply(port(HubActions), SHIPPED_ACTIONS),
                supply(port(PackagedGraphs), GRAPHS_PACKAGED),
                supply(port(PackagedSystemArtifacts), SYSTEM_ARTIFACTS_PACKAGED),
                supply(port(HubVersionWindow), HubVersionWindow(__version__, VERSION_WINDOW)),
                supply(port(TracingSettings), TracingSettings("disabled")),
                supply(port(EgressBoot), boot),
                supply(port(StepHydrations), StepHydrations()),
                supply(port(GraphReconciliations), GraphReconciliations()),
                supply(port(ClosedTenantForgetting), ClosedTenantForgetting()),
                supply(port(CloseIntentDrainers), CloseIntentDrainers()),
                supply(port(TenantCadences), TenantCadences()),
                supply(port(TenantEventDerivations), TenantEventDerivations()),
                supply(port(TenantAnnotations), TenantAnnotations()),
                *exporting,
            )
        ),
    )
    try:
        yield owner
    finally:
        owner.close()
        engine.dispose()


def test_every_routes_container_dependencies_resolve_at_the_lifetime_it_runs_in(
    _hub_routes: list[RouteDependency], _process: OwnedChild
) -> None:
    assert {(each.route, each.dependency) for each in _hub_routes} >= {
        ("GET /api/findings", IReadFindingRepository),
        ("POST /api/findings/resolve", FindingExitService),
        ("GET /api/config/export", UrgencyReading),
        ("POST /api/config/apply", ConfigApplication),
        ("GET /api/config/changes", IReadConfigChanges),
        ("GET /api/secrets", ISecretCatalog),
        ("GET /api/forges/{forge}", ForgeBudgets),
        ("POST /api/forges", ConfigAuthoring),
        ("POST /api/credentials/{credential}/checks", CredentialReadiness),
        ("GET /api/credentials/{credential}", IReadCredentialRepository),
        ("GET /api/repositories/{repository}", IReadRepositoryRecordRepository),
        ("PATCH /api/repositories/{repository}", ConfigAuthoring),
        ("GET /api/work-sources", IWorkSourceRegistry),
        ("POST /api/work-sources/{source}/items", DefaultGraphService),
        ("DELETE /api/work-sources/{source}/items/{ref}", ChunkFrameLoader),
        ("GET /api/work-sources/{source}/items", LiveHolderReads),
        ("POST /api/projects", ProjectAuthoring),
        ("GET /api/projects", IReadProjectRepository),
        ("GET /api/runners", FleetService),
        ("POST /api/runners", RunnerEnrollmentService),
        ("POST /api/hosts", HostEnrollmentService),
        ("POST /api/hosts/{host_id}/retire", HostRetirementService),
        ("POST /api/fleet/host", HostReportService),
        ("POST /api/fleet/host/events", HostFactIngestService),
        ("PUT /api/fleet/host/mark/icon", MarkIconUploads),
        ("PUT /api/fleet/runners/{runner_id}/mark/icon", MarkIconUploads),
        ("POST /api/fleet/runners", FleetService),
    }
    narrowed = ("/api/findings", "/api/config", "/api/secrets", "/api/forges", "/api/credentials", "/api/repositories")
    narrowed += (
        "/api/work-sources",
        "/api/projects",
        "/api/hosts",
        "/api/fleet/host",
        "/api/members",
        "/api/users",
        "/api/invitations",
    )
    assert all(each.tenant for each in _hub_routes if each.route.split(" ")[1].startswith(narrowed))
    hub_only = ("/api/auth", "/api/me", "/api/admin/hub-admins", "/api/fleet/identity")
    assert [
        each.route
        for each in _hub_routes
        if each.tenant
        and any(each.route.split(" ")[1] == p or each.route.split(" ")[1].startswith(f"{p}/") for p in hub_only)
    ] == []
    assert {(each.route, each.dependency) for each in _hub_routes} >= {
        ("GET /api/auth/authorize", SigningKeyService | None),
        ("GET /api/auth/jwks.json", SigningKeyService | None),
        ("POST /api/auth/cli/token", AuthService),
        ("POST /api/auth/rotate-signing-key", SigningKeyService | None),
        ("GET /api/auth/providers", IOAuthProviderRegistry | None),
        ("POST /api/auth/logout", IReadSessionRepository | None),
        ("GET /api/me", IReadSessionRepository | None),
        ("GET /api/me", OpenTenants | None),
        ("GET /api/fleet/identity", OpenTenants),
        ("PUT /api/admin/hub-admins/{user_id}", HubAdministrators),
        ("GET /api/auth/{name}/callback", SignIn),
        ("GET /api/members", TenantMembers),
        ("POST /api/users/{user_id}/role", TenantMembers),
        ("POST /api/invitations", InvitationService),
    }
    assert {(each.route, each.dependency) for each in _hub_routes} >= {
        ("GET /api/events/stream", EventBroker),
        ("GET /api/events/stream", IReadRunnerRegistry),
        ("GET /api/events", IReadChunkEventsRepository),
        ("GET /api/events", OpenEscalationReads),
        ("GET /api/activity", IClock),
        ("GET /api/chunks/{chunk_id}/transcripts", IReadTranscriptSegments),
        ("GET /api/env-timeline", EnvTimelineReading),
        ("GET /api/env-timeline/step/transcript", IReadTranscriptSegments),
        ("GET /api/spend", IReadChunkUsageRepository),
        ("POST /api/analytics/re-derive", EventDerivationService),
        ("GET /api/analytics/events/ndjson", IReadAnalyticsEventQueries),
        ("GET /api/analytics/spend/chunks/ndjson", IReadOperationalAnalytics),
        ("GET /api/admin/events", IReadHubEventLog),
        ("GET /api/admin/invariants", HubInvariantCheck),
        ("GET /api/traces/status", TraceStatusReader),
        ("POST /api/traces/replay", TraceReplay),
        ("GET /api/egress/status", EgressStatusReader),
        ("POST /api/egress/reset", EgressReset),
        ("POST /api/egress/backfill", EgressBackfill),
        ("GET /api/fleet/chunk-statuses", IReadChunkRouteRepository),
        ("POST /api/fleet/transcripts", TranscriptIngestService),
        ("GET /api/fleet/chunks/{chunk_id}/analytics/counts/files", IReadAnalyticsEventQueries),
        ("GET /api/fleet/chunks/{chunk_id}/analytics/spend/nodes", IReadOperationalAnalytics),
    }
    assert [each.route for each in _hub_routes if each.route.split(" ")[1] == "/api/admin/events" and each.tenant] == []
    exports = ("/api/traces", "/api/egress")
    assert [each.route for each in _hub_routes if each.route.split(" ")[1].startswith(exports) and each.tenant] == []
    assert unresolved_route_dependencies(_hub_routes, _process) == []


def test_optional_services_share_their_process_instances(_process: OwnedChild) -> None:
    resolver = _process.resolver
    assert resolver.get(ReadinessService | None) is resolver.get(ReadinessService)
    assert resolver.get(HubSettingsAuthoring | None) is resolver.get(HubSettingsAuthoring)


@pytest.mark.parametrize("store_backed", [True, False], ids=["store-backed", "store-free"])
def test_missing_optional_settings_and_readiness(store_backed: bool) -> None:
    owner = build_container(_hub(store_backed=store_backed), HUB_LIFETIMES, owner="guard", values=ScopeValues())
    try:
        assert owner.resolver.get(HubSettingsAuthoring | None) is None
        with pytest.raises(ServiceAbsent):
            owner.resolver.get(HubSettingsAuthoring)
        if not store_backed:
            assert owner.resolver.get(ReadinessService | None) is None
            with pytest.raises(ServiceAbsent):
                owner.resolver.get(ReadinessService)
    finally:
        owner.close()


@_EVERY_GRAPH
def test_optional_readiness_and_authoring_are_process_scoped(
    store_backed: bool, settings: bool, versions: bool, exports: bool, controlled: bool
) -> None:
    registry = _hub(
        store_backed=store_backed,
        settings=settings,
        versions=versions,
        trace_export=exports,
        egress_export=exports,
        controlled_clock=controlled,
    )
    for key, target in (
        (ReadinessService | None, ReadinessService if store_backed else None),
        (HubSettingsAuthoring | None, HubSettingsAuthoring if settings else None),
    ):
        entries = [entry for entry in registry.entries if entry.key == key]
        assert len(entries) == 1
        assert entries[0].kind is Kind.OPTIONAL
        assert entries[0].lifetime is Lifetime.PROCESS
        assert entries[0].target_key is target


def test_the_every_route_gate_fails_a_planted_unregistered_and_a_tenant_service_off_a_tenant(
    _process: OwnedChild,
) -> None:
    planted = [
        RouteDependency("GET /planted/unregistered", tenant=True, dependency=_Unregistered),
        RouteDependency("GET /planted/hub-level", tenant=False, dependency=FindingExitService),
        RouteDependency("GET /planted/optional", tenant=False, dependency=_Unregistered | None),
    ]
    assert unresolved_route_dependencies(planted, _process) == [
        "GET /planted/unregistered: _Unregistered in a tenant request: NoFactoryError",
        "GET /planted/hub-level: FindingExitService in the process: NoFactoryError",
        f"GET /planted/optional: {_Unregistered | None} in the process: NoFactoryError",
    ]


def test_the_every_route_walk_finds_a_container_dependency_on_a_planted_route() -> None:
    app = FastAPI()
    tenant_router = APIRouter(dependencies=[Depends(tenant_bound)])

    @tenant_router.get("/planted/tenant")
    @inject_sync
    def tenant_route(exits: FromDishka[FindingExitService]) -> None:
        del exits

    @app.get("/planted/process")
    @inject_sync
    def process_route(reads: FromDishka[HubScopedReads]) -> None:
        del reads

    app.include_router(tenant_router)
    assert route_dependencies(app) == [
        RouteDependency("GET /planted/process", tenant=False, dependency=HubScopedReads),
        RouteDependency("GET /planted/tenant", tenant=True, dependency=FindingExitService),
        RouteDependency("GET /planted/tenant", tenant=True, dependency=OpenTenants),
        RouteDependency("GET /planted/tenant", tenant=True, dependency=IReadMembershipRepository),
        RouteDependency("GET /planted/tenant", tenant=True, dependency=IReadTenantGrants),
        RouteDependency("GET /planted/tenant", tenant=True, dependency=IReadSessionRepository | None),
        RouteDependency("GET /planted/tenant", tenant=True, dependency=AuthService | None),
        RouteDependency("GET /planted/tenant", tenant=True, dependency=HubConfig),
        RouteDependency("GET /planted/tenant", tenant=True, dependency=MachineCredentials),
    ]


class _ReachesTheProcess:
    def __init__(self, process: HubProcess | None) -> None:
        self.process = process


def _reaches_the_resolver(resolver: Resolver) -> _NeedsUnregistered:
    return _NeedsUnregistered(resolver.get(_Unregistered))


def _reaches_the_scopes(open_scope: Callable[[OwnedChild], _Unregistered]) -> _Unregistered:
    return _Unregistered()


def test_the_typed_accessor_gate_fails_a_planted_resolver_process_and_scope_parameter() -> None:
    registry = _hub(store_backed=True)
    registry.factory(_reaches_the_resolver, lifetime=Lifetime.PROCESS)
    registry.service(_ReachesTheProcess, lifetime=Lifetime.TENANT)
    registry.factory(_reaches_the_scopes, lifetime=Lifetime.TENANT)
    assert typed_accessor_violations(registry) == [
        "_reaches_the_resolver parameter 'resolver' takes Resolver",
        "_ReachesTheProcess parameter 'process' takes HubProcess",
        "_reaches_the_scopes parameter 'open_scope' takes OwnedChild",
    ]
