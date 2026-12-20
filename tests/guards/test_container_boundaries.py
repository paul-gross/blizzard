"""The registry's boundaries: dishka stays inside the translation package, and wiring modules stay apart.

Both gates run over the real source and over planted trees, where each helper fails the case it exists to catch."""

from pathlib import Path
from typing import Protocol

import pytest

from tests.support.container_guards import (
    CLI_ROOTS,
    HUB_ROOTS,
    alias_identity_violations,
    default_factory_violations,
    dishka_importers,
    duplicate_owners,
    graph_builds,
    lifetime_violations,
    role_key_violations,
    root_registration_violations,
    wiring_boundary_violations,
)
from tests.support.repo_files import repo_root
from winter_fleet.foundation.registry.interface import Lifetime, port
from winter_fleet.foundation.registry.internal.recording import RecordingRegistry
from winter_fleet.foundation.registry.internal.translation import HOST_LIFETIMES, HUB_LIFETIMES
from winter_fleet.foundation.registry.scopes import ScopeValues

_SRC = repo_root() / "src" / "winter_fleet"


class Engine:
    pass


class Store:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine


class Needs:
    def __init__(self, store: Store, limit: int = 3) -> None:
        self.store = store
        self.limit = limit


class IRole(Protocol):
    engine: Engine


def test_only_the_translation_package_imports_dishka() -> None:
    assert dishka_importers(_SRC) == []


def test_wiring_modules_import_no_other_wiring_and_no_adapter() -> None:
    assert wiring_boundary_violations(_SRC) == []


def _plant(tmp_path: Path, files: dict[str, str]) -> Path:
    for relative, text in files.items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return tmp_path


def test_the_dishka_gate_fails_a_planted_importer_and_passes_the_package(tmp_path: Path) -> None:
    root = _plant(
        tmp_path,
        {
            "hub/leak.py": "import dishka\n",
            "hub/also.py": "from dishka.integrations import fastapi\n",
            "foundation/registry/internal/ok.py": "from dishka import Provider\n",
            "hub/api/findings.py": "from dishka.integrations.fastapi import FromDishka, inject_sync\n",
            "hub/api/provider.py": "from dishka.integrations.fastapi import FromDishka\nfrom dishka import Provider\n",
            "hub/api/whole.py": "from dishka.integrations import fastapi\n",
            "hub/domain/findings.py": "from dishka.integrations.fastapi import FromDishka\n",
            "runner/api/usage.py": "from dishka.integrations.fastapi import FromDishka, inject_sync\n",
            "runner/app.py": "from dishka.integrations.fastapi import FromDishka\n",
            "runner/composition.py": "from dishka.integrations.fastapi import FromDishka\n",
            "runner/api/provider.py": "from dishka import Provider\n",
            "runner/app/leak.py": "from dishka.integrations.fastapi import FromDishka\n",
            "runner/usage/wiring.py": "import dishka\n",
        },
    )
    assert dishka_importers(root) == [
        "hub/also.py",
        "hub/api/provider.py",
        "hub/api/whole.py",
        "hub/domain/findings.py",
        "hub/leak.py",
        "runner/api/provider.py",
        "runner/app/leak.py",
        "runner/composition.py",
        "runner/usage/wiring.py",
    ]


def test_the_wiring_gate_catches_planted_cross_area_and_adapter_imports(tmp_path: Path) -> None:
    root = _plant(
        tmp_path,
        {
            "findings/wiring.py": (
                "from winter_fleet.foundation.registry.interface import Registry\n"
                "from winter_fleet.chunks.wiring import register\n"
                "from winter_fleet.chunks.internal.store import Store\n"
                "from winter_fleet.findings.service import Service\n"
            ),
            "chunks/wiring.py": "from winter_fleet.foundation.registry.interface import Registry\n",
            "chunks/service.py": "from winter_fleet.findings.wiring import register\n",
        },
    )
    assert wiring_boundary_violations(root) == [
        "findings/wiring.py: imports the adapter winter_fleet.chunks.internal.store",
        "findings/wiring.py: imports another area's wiring winter_fleet.chunks.wiring",
    ]


def test_the_wiring_gate_catches_a_domain_wiring_reaching_outside_the_domain(tmp_path: Path) -> None:
    root = _plant(
        tmp_path,
        {
            "hub/domain/chunks/wiring.py": (
                "from winter_fleet.foundation.registry.interface import Registry\n"
                "from winter_fleet.hub.events.broker import EventBroker\n"
                "from winter_fleet.hub.work_sources.source import IWorkSourceRegistry\n"
                "from winter_fleet.hub.domain.chunks.service import Service\n"
                "from winter_fleet.hub.tenancy import STORE_UNAVAILABLE\n"
            ),
            "hub/events/wiring.py": (
                "from winter_fleet.foundation.registry.interface import Registry\n"
                "from winter_fleet.hub.events.broker import EventBroker\n"
            ),
        },
    )
    assert wiring_boundary_violations(root) == [
        "hub/domain/chunks/wiring.py: imports winter_fleet.hub.events.broker from outside the domain",
        "hub/domain/chunks/wiring.py: imports winter_fleet.hub.work_sources.source from outside the domain",
    ]


def test_the_wiring_gate_catches_a_runner_area_wiring_reaching_outside_its_package(tmp_path: Path) -> None:
    root = _plant(
        tmp_path,
        {
            "runner/throttle/wiring.py": (
                "from winter_fleet.foundation.registry.interface import Lifetime, Registry\n"
                "from winter_fleet.runner.throttle.floor_clear import SubscriptionFloorClearService\n"
                "from winter_fleet.runner.leases.takeover import TakeoverService\n"
                "from winter_fleet.foundation.clock import IClock\n"
            ),
        },
    )
    assert wiring_boundary_violations(root) == [
        "runner/throttle/wiring.py: imports winter_fleet.foundation.clock from outside its own package",
        "runner/throttle/wiring.py: imports winter_fleet.runner.leases.takeover from outside its own package",
    ]


def test_the_wiring_gate_holds_a_suffixed_runner_wiring_to_its_own_package(tmp_path: Path) -> None:
    root = _plant(
        tmp_path,
        {
            "runner/cli/daemon_wiring.py": (
                "from winter_fleet.foundation.registry.interface import Registry\n"
                "from winter_fleet.runner.cli.daemon import DaemonDoor\n"
                "from winter_fleet.runner.leases.takeover import TakeoverService\n"
            )
        },
    )
    assert wiring_boundary_violations(root) == [
        "runner/cli/daemon_wiring.py: imports winter_fleet.runner.leases.takeover from outside its own package"
    ]


@pytest.mark.parametrize(
    "text",
    [
        "from winter_fleet.foundation.registry.interface import Registry\n",
        "from winter_fleet.foundation.registry.interface import Lifetime, Ref\n",
        "from winter_fleet.foundation.registry.interface import port as role\n",
        "from winter_fleet.foundation.registry.interface import *\n",
        "from winter_fleet.foundation.registry import interface\n",
        "import winter_fleet.foundation.registry.interface\n",
    ],
)
def test_the_wiring_gate_fails_a_runner_module_registering_outside_wiring(tmp_path: Path, text: str) -> None:
    root = _plant(tmp_path, {"runner/loop/host_tick.py": text})
    assert wiring_boundary_violations(root) == [
        "runner/loop/host_tick.py: imports a registration name outside area wiring and the process roots"
    ]


def test_the_wiring_gate_admits_registration_names_in_wiring_and_roots_and_the_rest_anywhere(tmp_path: Path) -> None:
    root = _plant(
        tmp_path,
        {
            "runner/loop/wiring.py": "from winter_fleet.foundation.registry.interface import Registry, port\n",
            "runner/cli/daemon_wiring.py": "from winter_fleet.foundation.registry.interface import Registry\n",
            "runner/host_root.py": "from winter_fleet.foundation.registry.interface import Registry\n",
            "runner/api/resolution.py": (
                "from winter_fleet.foundation.registry.interface import Lifetime, ServiceAbsent\n"
            ),
        },
    )
    assert wiring_boundary_violations(root) == []


def test_process_command_wiring_may_use_the_foundation_clock_role(tmp_path: Path) -> None:
    root = _plant(
        tmp_path,
        {
            "runner/process/wiring.py": (
                "from winter_fleet.foundation.registry.interface import Registry\n"
                "from winter_fleet.foundation.clock import IMonotonicClock\n"
                "from winter_fleet.runner.leases.takeover import TakeoverService\n"
            )
        },
    )
    assert wiring_boundary_violations(root) == [
        "runner/process/wiring.py: imports winter_fleet.runner.leases.takeover from outside its own package"
    ]


def test_the_wiring_gate_admits_an_adapter_wiring_its_own_internal_and_a_process_root(tmp_path: Path) -> None:
    root = _plant(
        tmp_path,
        {
            "hub/store/wiring.py": (
                "from winter_fleet.foundation.registry.interface import Registry\n"
                "from winter_fleet.hub.store.internal.finding_store import FindingStore\n"
            ),
            "hub/store/other.py": (
                "from winter_fleet.foundation.registry.interface import Registry\n"
                "from winter_fleet.hub.store.internal.finding_store import FindingStore\n"
            ),
            "hub/domain/findings/wiring.py": (
                "from winter_fleet.foundation.registry.interface import Registry\n"
                "from winter_fleet.hub.store.internal.finding_store import FindingStore\n"
            ),
            "hub/process_root.py": (
                "from winter_fleet.foundation.registry.interface import Registry\n"
                "from winter_fleet.hub.store.internal.finding_store import FindingStore\n"
                "from winter_fleet.hub.store.wiring import register\n"
            ),
        },
    )
    assert wiring_boundary_violations(root) == [
        "hub/domain/findings/wiring.py: imports the adapter winter_fleet.hub.store.internal.finding_store",
        "hub/store/other.py: imports the adapter winter_fleet.hub.store.internal.finding_store",
    ]
    assert wiring_boundary_violations(root, roots=frozenset()) == [
        "hub/domain/findings/wiring.py: imports the adapter winter_fleet.hub.store.internal.finding_store",
        "hub/process_root.py: imports the adapter winter_fleet.hub.store.internal.finding_store",
        "hub/process_root.py: imports another area's wiring winter_fleet.hub.store.wiring",
        "hub/store/other.py: imports the adapter winter_fleet.hub.store.internal.finding_store",
    ]


def test_the_wiring_gate_passes_a_wiring_module_that_imports_its_own_area(tmp_path: Path) -> None:
    root = _plant(
        tmp_path,
        {
            "findings/wiring.py": (
                "from winter_fleet.foundation.registry.interface import Registry\n"
                "from winter_fleet.findings.service import Service\n"
            ),
        },
    )
    assert wiring_boundary_violations(root) == []


def _registry() -> RecordingRegistry:
    registry = RecordingRegistry()
    registry.service(Engine, lifetime=Lifetime.PROCESS)
    return registry


def test_graph_builds_fails_a_missing_dependency_and_passes_a_complete_graph() -> None:
    complete = _registry()
    complete.service(Store, lifetime=Lifetime.PROCESS)
    assert graph_builds(complete, HUB_LIFETIMES, ScopeValues()) == []
    incomplete = RecordingRegistry()
    incomplete.service(Store, lifetime=Lifetime.PROCESS)
    assert len(graph_builds(incomplete, HUB_LIFETIMES, ScopeValues())) == 1


def test_duplicate_owners_flags_a_second_owner_only() -> None:
    assert duplicate_owners(_registry()) == []
    twice = _registry()
    twice.service(Engine, lifetime=Lifetime.PROCESS)
    assert duplicate_owners(twice) == ["Engine has 2 owners"]


def test_lifetime_violations_flag_a_lifetime_off_the_process_path() -> None:
    assert lifetime_violations(_registry(), HUB_LIFETIMES) == []
    assert lifetime_violations(_registry(), HOST_LIFETIMES) == []
    off = RecordingRegistry()
    off.service(Engine, lifetime=Lifetime.RUNNER)
    assert len(lifetime_violations(off, HUB_LIFETIMES)) == 1


def test_alias_identity_flags_an_alias_whose_target_has_two_owners() -> None:
    registry = RecordingRegistry()
    engine = registry.service(Engine, lifetime=Lifetime.PROCESS)
    registry.alias(port(Engine), engine)
    assert alias_identity_violations(registry) == []
    clean = RecordingRegistry()
    owned = clean.service(Store, lifetime=Lifetime.PROCESS)
    clean.alias(port(IRole), owned)
    assert alias_identity_violations(clean) == []
    doubled = RecordingRegistry()
    first = doubled.service(Store, lifetime=Lifetime.PROCESS)
    doubled.service(Store, lifetime=Lifetime.PROCESS)
    doubled.alias(port(IRole), first)
    assert len(alias_identity_violations(doubled)) == 1


def test_role_keys_flag_two_roles_over_one_key() -> None:
    clean = RecordingRegistry()
    store = clean.service(Store, lifetime=Lifetime.PROCESS)
    clean.alias(port(IRole), store)
    assert role_key_violations(clean) == []
    clashing = RecordingRegistry()
    store = clashing.service(Store, lifetime=Lifetime.PROCESS)
    clashing.alias(port(IRole), store)
    clashing.alias(port(IRole), store)
    assert len(role_key_violations(clashing)) == 1


def test_default_factory_violations_flag_a_defaulted_constructor() -> None:
    assert default_factory_violations(_registry()) == []
    defaulted = _registry()
    defaulted.service(Needs, lifetime=Lifetime.PROCESS)
    assert default_factory_violations(defaulted) == ["Needs parameter 'limit' has a default"]


def test_the_area_root_gate_fails_a_registration_planted_in_each_root(tmp_path: Path) -> None:
    planted = {
        Path("hub/process_root.py"): "def register_hub(registry):\n    registry.service(Store, lifetime=1)\n",
        Path("hub/app.py"): "def build(registry, ref):\n    registry.alias(port(IRole), ref)\n",
        Path("hub/composition.py"): "def build(registry):\n    registry.factory(build_core, lifetime=1)\n",
    }
    assert set(planted) == set(HUB_ROOTS)
    root = _plant(tmp_path, {str(relative): text for relative, text in planted.items()})
    assert root_registration_violations(root) == [
        "hub/app.py:2: calls .alias(...)",
        "hub/composition.py:2: calls .factory(...)",
        "hub/process_root.py:2: calls .service(...)",
    ]


def test_the_area_root_gate_fails_a_registration_planted_in_each_cli_root(tmp_path: Path) -> None:
    planted = {
        Path("cli/command_root.py"): "def build(registry):\n    registry.context(port(IRole), lifetime=1)\n",
        Path("hub/cli/command.py"): "def build(registry):\n    registry.factory(build, lifetime=1)\n",
        Path("hub/cli/local_command.py"): "def build(registry):\n    registry.service(Store, lifetime=1)\n",
        Path("hub/cli/local_root.py"): "def build(registry):\n    registry.alias(port(IRole), owned)\n",
        Path("cli/dev.py"): "def build(registry):\n    registry.context(port(IRole), lifetime=1)\n",
        Path("hub/cli/invariants.py"): "def build(registry):\n    registry.factory(build, lifetime=1)\n",
        Path("runner/cli/local_root.py"): "def build(registry):\n    registry.resource(open_store, lifetime=1)\n",
        Path("runner/cli/host_command_root.py"): "def build(registry):\n    registry.factory(build, lifetime=1)\n",
        Path("runner/cli/store_file_roots.py"): "def build(registry):\n    registry.context(port(IRole), lifetime=1)\n",
        Path("runner/cli/container_command.py"): "def build(registry):\n    registry.service(Store, lifetime=1)\n",
        Path("runner/cli/daemon_command.py"): "def build(registry):\n    registry.resource(open_store, lifetime=1)\n",
        Path("runner/cli/local_command.py"): "def build(registry):\n    registry.factory(build, lifetime=1)\n",
        Path("runner/cli/command_base.py"): "def build(registry):\n    registry.alias(port(IRole), Store)\n",
    }
    assert set(planted) == set(CLI_ROOTS)
    root = _plant(tmp_path, {str(relative): text for relative, text in planted.items()})
    assert root_registration_violations(root, CLI_ROOTS) == [
        "cli/command_root.py:2: calls .context(...)",
        "cli/dev.py:2: calls .context(...)",
        "hub/cli/command.py:2: calls .factory(...)",
        "hub/cli/invariants.py:2: calls .factory(...)",
        "hub/cli/local_command.py:2: calls .service(...)",
        "hub/cli/local_root.py:2: calls .alias(...)",
        "runner/cli/command_base.py:2: calls .alias(...)",
        "runner/cli/container_command.py:2: calls .service(...)",
        "runner/cli/daemon_command.py:2: calls .resource(...)",
        "runner/cli/host_command_root.py:2: calls .factory(...)",
        "runner/cli/local_command.py:2: calls .factory(...)",
        "runner/cli/local_root.py:2: calls .resource(...)",
        "runner/cli/store_file_roots.py:2: calls .context(...)",
    ]
