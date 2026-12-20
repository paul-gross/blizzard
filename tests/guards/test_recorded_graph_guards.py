"""The container-only gates over every recorded graph (``bzh:dependency-injection``): no provider takes a service bag, a
locator or a lifecycle owner; every parameter is a registered key or classified; no source hand-builds what a graph
owns; no adapter is built twice in one graph; the edge registrar defines no provider and registers only edge
providers; and an area's own edit keeps its graph through an unchanged root passing every gate. Each gate fails its
planted case."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

from tests.support.container_guards import (
    REGISTRATION_FREE_ROOTS,
    RETIRED_LOCATOR_NAMES,
    EndState,
    OwnedClasses,
    adapter_instance_violations,
    alias_identity_violations,
    app_state_slot_violations,
    bag_dependency_violations,
    bag_signature_violations,
    default_factory_violations,
    duplicate_owners,
    edge_admission_violations,
    graph_builds,
    handler_locator_violations,
    lifetime_violations,
    owned_classes,
    role_key_violations,
    root_registration_violations,
    service_bundle_violations,
    typed_accessor_violations,
    unclassified_parameters,
    unregistered_constructions,
)
from tests.support.recorded_graphs import (
    HOST_SHAPES,
    HUB_SHAPES,
    RecordedGraph,
    edge_registrar_graph,
    every_recorded_graph,
)
from tests.support.repo_files import repo_root
from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.registry.interface import Lifetime, Registry, port, unsupplied
from winter_fleet.foundation.registry.internal.recording import RecordingRegistry
from winter_fleet.foundation.registry.scopes import OwnedChild
from winter_fleet.hub.domain.config_apply import wiring as config_apply_wiring
from winter_fleet.hub.process_root import HubProcess
from winter_fleet.hub.store.internal.finding_store import FindingStore
from winter_fleet.runner.auth.hub_auth_mode import IHubAuthMode
from winter_fleet.runner.composition import (
    HostProcess,
)
from winter_fleet.runner.hosting.model import (
    RunnerProcess,
)
from winter_fleet.runner.leases import wiring as leases_wiring
from winter_fleet.runner.leases.liveness import IWriteLeaseLivenessRepository, LeaseLivenessService
from winter_fleet.runner.stores import HostReadStores, HostStores, RunnerStores
from winter_fleet.runner.throttle.pause import PauseService

_SRC = repo_root() / "src" / "winter_fleet"
_GRAPHS = every_recorded_graph()
_EACH_GRAPH = pytest.mark.parametrize("graph", _GRAPHS, ids=lambda graph: graph.name)


@pytest.fixture(scope="module")
def _owned() -> OwnedClasses:
    return owned_classes([graph.record() for graph in _GRAPHS])


def test_the_enumerator_holds_every_hub_and_host_shape_and_a_command_graph_of_each_cli() -> None:
    names = {graph.name for graph in _GRAPHS}

    assert len(names) == len(_GRAPHS)
    assert {graph.name for graph in (*HUB_SHAPES, *HOST_SHAPES)} <= names
    assert {"tick-registered", "tick-unregistered", "host-free", "store-reset", "dev-client"} <= names
    assert any(name.startswith("hub ") for name in names)
    assert any(name.startswith("runner ") for name in names)


@_EACH_GRAPH
def test_no_provider_in_any_graph_takes_a_bag_a_locator_or_a_lifecycle_owner(graph: RecordedGraph) -> None:
    assert bag_signature_violations(graph.record()) == []


def _takes_the_host(host: HostProcess) -> HostReadStores:
    raise NotImplementedError


def _takes_a_runner(runner: RunnerProcess) -> PauseService:
    raise NotImplementedError


def _takes_the_hub(hub: HubProcess) -> FindingStore:
    raise NotImplementedError


def _takes_the_runner_stores(stores: RunnerStores, host_stores: HostStores) -> LeaseLivenessService:
    raise NotImplementedError


def _takes_a_child(child: OwnedChild) -> IClock:
    raise NotImplementedError


def test_the_bag_gate_fails_a_planted_owner_resolver_and_store_bundle_parameter() -> None:
    registry = RecordingRegistry()
    registry.factory(_takes_the_host, lifetime=Lifetime.PROCESS)
    registry.factory(_takes_a_runner, lifetime=Lifetime.RUNNER)
    registry.factory(_takes_the_hub, lifetime=Lifetime.PROCESS)
    registry.factory(_takes_the_runner_stores, lifetime=Lifetime.RUNNER)
    registry.factory(_takes_a_child, lifetime=Lifetime.PROCESS)

    assert bag_signature_violations(registry) == [
        "_takes_the_host parameter 'host' takes HostProcess",
        "_takes_a_runner parameter 'runner' takes RunnerProcess",
        "_takes_the_hub parameter 'hub' takes HubProcess",
        "_takes_the_runner_stores parameter 'stores' takes RunnerStores",
        "_takes_the_runner_stores parameter 'host_stores' takes HostStores",
        "_takes_a_child parameter 'child' takes OwnedChild",
    ]
    assert bag_dependency_violations([("GET /planted", RunnerStores | None)]) == ["GET /planted takes RunnerStores"]


class Services:
    """A retired bag's name, planted."""


def _takes_a_retired_bag(services: Services) -> IClock:
    raise NotImplementedError


def test_the_bag_gate_fails_a_planted_retired_bag_by_name() -> None:
    registry = RecordingRegistry()
    registry.factory(_takes_a_retired_bag, lifetime=Lifetime.PROCESS)

    assert bag_signature_violations(registry) == ["_takes_a_retired_bag parameter 'services' takes Services"]


def test_the_retired_names_are_the_class_names_the_ast_grep_rule_refuses() -> None:
    rule = yaml.safe_load((repo_root() / "contracts" / "ast-grep" / "rules" / "retired-locators.yml").read_text())
    pattern = next(each["regex"] for each in rule["rule"]["any"] if each.get("kind") == "identifier")
    names = set(pattern.removeprefix("^(").removesuffix(")$").split("|"))

    assert {name for name in names if name[:1].isupper()} == RETIRED_LOCATOR_NAMES


@_EACH_GRAPH
def test_no_graph_registers_or_supplies_a_bag_of_services(graph: RecordedGraph) -> None:
    assert service_bundle_violations(graph.record()) == []


@dataclass(frozen=True)
class PlantedBag:
    """A field-only record of two registered services, planted."""

    clock: IClock
    auth: IHubAuthMode | None


def test_the_service_bundle_gate_fails_a_planted_registered_and_context_supplied_bag() -> None:
    registered = RecordingRegistry()
    registered.context(port(IClock), lifetime=Lifetime.PROCESS)
    registered.context(port(IHubAuthMode), lifetime=Lifetime.PROCESS)
    supplied = RecordingRegistry()
    supplied.context(port(IClock), lifetime=Lifetime.PROCESS)
    supplied.context(port(IHubAuthMode), lifetime=Lifetime.PROCESS)
    registered.service(PlantedBag, lifetime=Lifetime.PROCESS)
    supplied.context(port(PlantedBag), lifetime=Lifetime.PROCESS)

    assert service_bundle_violations(registered) == ["PlantedBag bundles IClock, IHubAuthMode"]
    assert service_bundle_violations(supplied) == ["PlantedBag bundles IClock, IHubAuthMode"]


def test_the_apps_hold_only_classified_app_state_slots() -> None:
    assert app_state_slot_violations(_SRC) == []


def test_the_app_state_gate_fails_a_planted_service_slot_and_bridge_read(tmp_path: Path) -> None:
    root = _plant(
        tmp_path,
        {
            "runner/app.py": (
                "def create_app(app, resolver):\n"
                "    app.state.shutdown = object()\n"
                "    clock = resolver.get(IClock)\n"
                "    app.state.host_resolver = clock\n"
                "    app.state.clock = resolver.get(IClock)\n"
            ),
            "hub/app.py": "def create_app(app):\n    app.state.shutdown = object()\n",
            "runner/api/wiring.py": "def clock(request):\n    return request.app.state.clock\n",
            "hub/api/resolution.py": "def shutdown(request):\n    return request.app.state.shutdown\n",
        },
    )

    assert app_state_slot_violations(root) == [
        "runner/api/wiring.py:2: reads the unclassified slot 'clock'",
        "runner/app.py:4: sets 'host_resolver' to a resolved service",
        "runner/app.py:5: sets the unclassified slot 'clock'",
    ]


def test_no_handler_reaches_a_resolver_outside_the_request_bridges() -> None:
    assert handler_locator_violations(_SRC) == []


def test_the_handler_locator_gate_fails_a_planted_resolver_read_in_a_route(tmp_path: Path) -> None:
    root = _plant(
        tmp_path,
        {
            "hub/api/resolution.py": (
                "def process_request(request):\n"
                "    setattr(request.state, _RESOLVER_STATE, hub_process(request).resolver)\n"
                "def hub_process(request) -> HubProcess:\n"
                "    return request.app.state.hub_process\n"
            ),
            "hub/api/planted.py": (
                "def request_resolver(request) -> Resolver:\n"
                "    return request.state.dishka_container\n"
                "def route(request):\n"
                "    return request_resolver(request).get(IClock)\n"
            ),
            "runner/api/nested/planted.py": (
                "def route(request):\n"
                "    getattr(request.state, RESOLVER_STATE).get(IClock)\n"
                "    return hub_process(request).resolver\n"
            ),
        },
    )

    assert handler_locator_violations(root) == [
        "hub/api/planted.py:2: reaches the request's container",
        "hub/api/planted.py:4: calls the locator request_resolver",
        "runner/api/nested/planted.py:2: reaches the request's container",
        "runner/api/nested/planted.py:3: calls the locator hub_process",
        "runner/api/nested/planted.py:3: reads .resolver",
    ]


@_EACH_GRAPH
def test_every_parameter_in_any_graph_is_a_registered_key_or_classified(graph: RecordedGraph) -> None:
    assert unclassified_parameters(graph.record()) == []


class _Unclassified:
    pass


def _takes_an_unclassified(value: _Unclassified) -> IClock:
    raise NotImplementedError


def test_the_classification_gate_fails_a_planted_unclassified_parameter_and_route_dependency() -> None:
    registry = RecordingRegistry()
    registry.factory(_takes_an_unclassified, lifetime=Lifetime.PROCESS)

    assert unclassified_parameters(registry, [("GET /planted", _Unclassified)]) == [
        f"_takes_an_unclassified parameter 'value' takes unclassified {_Unclassified!r}",
        f"GET /planted takes unclassified {_Unclassified!r}",
    ]


def test_no_module_hand_builds_a_class_a_graph_owns(_owned: OwnedClasses) -> None:
    assert unregistered_constructions(_SRC, _owned) == []


def _plant(root: Path, files: dict[str, str]) -> Path:
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def test_the_construction_gate_fails_a_planted_hand_built_owned_class(tmp_path: Path, _owned: OwnedClasses) -> None:
    root = _plant(
        tmp_path,
        {
            "hub/planted.py": (
                "from winter_fleet.runner.leases.liveness import LeaseLivenessService\n"
                "from winter_fleet.foundation.clock import SystemMonotonicClock\n"
                "def build(store, clock):\n"
                "    SystemMonotonicClock()\n"
                "    return LeaseLivenessService(store, clock)\n"
            ),
            "runner/leases/wiring.py": (
                "from winter_fleet.runner.leases.liveness import LeaseLivenessService\n"
                "def provide(store, clock):\n"
                "    return LeaseLivenessService(store, clock)\n"
            ),
        },
    )

    assert unregistered_constructions(root, _owned) == [
        "hub/planted.py:5: constructs winter_fleet.runner.leases.liveness.LeaseLivenessService"
    ]
    assert unregistered_constructions(root, _owned, classes={Path("hub/planted.py"): EndState.BORROWED_VALUE}) == []


def test_the_construction_gate_fails_a_class_registered_under_a_generic_key_built_outside_its_provider(
    tmp_path: Path, _owned: OwnedClasses
) -> None:
    root = _plant(
        tmp_path,
        {
            "hub/planted.py": (
                "from winter_fleet.runner.hosting.reconcile import HostRunnerSet, HostRunnerReconcile\n"
                "def build(roster, a, b, c):\n"
                "    HostRunnerSet(roster)\n"
                "    return HostRunnerSet[a, b, c](roster)\n"
            ),
            "runner/composition.py": (
                "from winter_fleet.runner.hosting.reconcile import HostRunnerReconcile\n"
                "def runner_reconcile(roster):\n"
                "    return HostRunnerReconcile(roster)\n"
            ),
        },
    )

    assert unregistered_constructions(root, _owned) == [
        "hub/planted.py:3: constructs winter_fleet.runner.hosting.reconcile.HostRunnerSet",
        "hub/planted.py:4: constructs winter_fleet.runner.hosting.reconcile.HostRunnerSet",
    ]


@_EACH_GRAPH
def test_no_graph_builds_one_adapter_twice(graph: RecordedGraph) -> None:
    assert adapter_instance_violations(graph.record()) == []


def test_the_adapter_instance_gate_fails_a_planted_second_registration_of_an_adapter() -> None:
    registry = RecordingRegistry()
    registry.service(FindingStore, lifetime=Lifetime.PROCESS)
    registry.service(FindingStore, lifetime=Lifetime.TENANT)

    assert adapter_instance_violations(registry) == ["FindingStore is built by 2 registrations"]


def test_no_root_but_the_edge_registrar_registers_anything_itself() -> None:
    assert root_registration_violations(_SRC, sorted(REGISTRATION_FREE_ROOTS)) == []


def test_the_root_gate_fails_a_registration_planted_in_the_host_root(tmp_path: Path) -> None:
    root = _plant(
        tmp_path,
        {
            str(relative): (
                "def register(registry):\n    registry.service(Store, lifetime=1)\n"
                if relative == Path("runner/host_root.py")
                else "def compose(registry):\n    area.register(registry)\n"
            )
            for relative in REGISTRATION_FREE_ROOTS
        },
    )

    assert root_registration_violations(root, sorted(REGISTRATION_FREE_ROOTS)) == [
        "runner/host_root.py:2: calls .service(...)"
    ]


def test_the_edge_registrar_registers_only_edge_providers() -> None:
    assert edge_admission_violations(edge_registrar_graph()) == []


def test_the_edge_gate_fails_a_planted_single_area_service_in_the_edge_registrar() -> None:
    registry = edge_registrar_graph()
    registry.service(LeaseLivenessService, lifetime=Lifetime.RUNNER)

    assert edge_admission_violations(registry) == [
        "LeaseLivenessService is defined in winter_fleet.runner.leases.liveness, outside the provider homes",
        "LeaseLivenessService reads and builds only the leases area's",
    ]


def _planted_provider() -> object:
    return object()


def _planted_no_parameter_provider() -> object:
    return object()


def test_the_edge_gate_fails_a_planted_provider_defined_in_the_edge_registrar() -> None:
    registry = edge_registrar_graph()
    registry.factory(_planted_provider, lifetime=Lifetime.PROCESS)
    registry.factory(_planted_no_parameter_provider, lifetime=Lifetime.PROCESS)

    home = "outside the provider homes"
    assert edge_admission_violations(registry) == [
        f"_planted_provider is defined in {__name__}, {home}",
        f"_planted_no_parameter_provider is defined in {__name__}, {home}",
    ]


def test_the_edge_gate_fails_a_planted_single_area_unsupplied_declaration_in_the_edge_registrar() -> None:
    registry = edge_registrar_graph()
    registry.factory(unsupplied(LeaseLivenessService, label="lease liveness"), lifetime=Lifetime.RUNNER)

    # An ``unsupplied`` declaration builds nothing, so its home is not judged.
    assert edge_admission_violations(registry) == [
        "unsupplied_LeaseLivenessService reads and builds only the leases area's"
    ]


class PlantedHubService:
    """A service an existing hub area plants in its own ``register``."""

    def __init__(self, clock: IClock) -> None:
        self.clock = clock


class PlantedHubConsumer:
    def __init__(self, planted: PlantedHubService) -> None:
        self.planted = planted


class PlantedRunnerService:
    """A service an existing runner area plants in its own ``register``, over a port the area holds."""

    def __init__(self, liveness: IWriteLeaseLivenessRepository) -> None:
        self.liveness = liveness


class PlantedRunnerConsumer:
    def __init__(self, planted: PlantedRunnerService, service: LeaseLivenessService) -> None:
        self.planted = planted
        self.service = service


def _planting(
    original: Callable[[Registry], None], service: type[object], consumer: type[object], lifetime: Lifetime
) -> Callable[[Registry], None]:
    def register(registry: Registry) -> None:
        original(registry)
        registry.service(service, lifetime=lifetime)
        registry.service(consumer, lifetime=lifetime)

    return register


def _every_gate(graph: RecordedGraph, owned: OwnedClasses) -> list[str]:
    registry = graph.record()
    return [
        *graph_builds(registry, graph.lifetimes, graph.values),
        *duplicate_owners(registry),
        *lifetime_violations(registry, graph.lifetimes),
        *alias_identity_violations(registry),
        *role_key_violations(registry),
        *default_factory_violations(registry),
        *typed_accessor_violations(registry),
        *bag_signature_violations(registry),
        *unclassified_parameters(registry),
        *adapter_instance_violations(registry),
        *unregistered_constructions(_SRC, owned),
    ]


def test_an_area_edit_through_an_unchanged_root_keeps_every_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        config_apply_wiring,
        "register",
        _planting(config_apply_wiring.register, PlantedHubService, PlantedHubConsumer, Lifetime.TENANT),
    )
    monkeypatch.setattr(
        leases_wiring,
        "register_runner_services",
        _planting(leases_wiring.register_runner_services, PlantedRunnerService, PlantedRunnerConsumer, Lifetime.RUNNER),
    )
    hub, host = HUB_SHAPES[0], HOST_SHAPES[0]
    owned = owned_classes([graph.record() for graph in _GRAPHS])

    assert {PlantedHubService, PlantedHubConsumer} <= {entry.key for entry in hub.record().entries}
    assert {PlantedRunnerService, PlantedRunnerConsumer} <= {entry.key for entry in host.record().entries}
    assert _every_gate(hub, owned) == []
    assert _every_gate(host, owned) == []


class _TakesTheHub:
    def __init__(self, hub: HubProcess) -> None:
        self.hub = hub


def test_an_area_edit_the_gates_refuse_fails_through_the_unchanged_root(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        config_apply_wiring,
        "register",
        _planting(config_apply_wiring.register, PlantedHubService, _TakesTheHub, Lifetime.TENANT),
    )
    hub = HUB_SHAPES[0]

    assert bag_signature_violations(hub.record()) == ["_TakesTheHub parameter 'hub' takes HubProcess"]
    assert _every_gate(hub, owned_classes([graph.record() for graph in _GRAPHS])) != []
