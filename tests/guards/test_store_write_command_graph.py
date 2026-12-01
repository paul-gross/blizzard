"""Each command graph a runner verb moving whole store files selects validates on the ``COMMAND`` lifetime and keeps every
registration rule: ``store reset``'s, over the host-directory administration and the store-file reach, and ``ingest``'s,
over the store-file reach and the ingest area. Each guard rejects a planted fault: a missing dependency, a second owner,
a registration off the ``COMMAND`` lifetime."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from blizzard import runner as runner_package
from blizzard.cli import command_root
from blizzard.foundation.clock import IClock
from blizzard.foundation.registry.interface import Lifetime, port
from blizzard.foundation.registry.internal.recording import OWNING, Kind, RecordingRegistry
from blizzard.foundation.registry.internal.translation import COMMAND_LIFETIMES
from blizzard.foundation.registry.scopes import ScopeValues, supply
from blizzard.runner.cli import runtime_wiring
from blizzard.runner.cli.host_directories import HostDirectories
from blizzard.runner.cli.store_file_roots import INGEST_AREAS, RESET_AREAS
from blizzard.runner.host_config import HostConfig
from blizzard.runner.hub.client import IHostRecordReader
from blizzard.runner.runner_ingest import IngestOptions
from blizzard.runner.transfer.ingest import IIngestStores, RunnerIngest
from blizzard.runner.transfer.runner_stores import IRunnerBoundStoresFactory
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


@dataclass(frozen=True)
class _Selected:
    """One verb's command graph: its areas, the values it opens with, and what the verb resolves from it."""

    name: str
    areas: tuple[command_root.Area, ...]
    values: ScopeValues
    composed: tuple[object, ...]

    def graph(self) -> RecordingRegistry:
        return command_root.registered(self.areas)


_GRAPHS = [
    _Selected(
        "store-reset",
        RESET_AREAS,
        ScopeValues((supply(runtime_wiring.CARRIER, object()), supply(port(IClock), object()))),
        (HostDirectories, IRunnerBoundStoresFactory),
    ),
    _Selected(
        "ingest",
        INGEST_AREAS,
        ScopeValues(
            (
                supply(port(HostConfig), object()),
                supply(port(IHostRecordReader), object()),
                supply(port(IngestOptions), object()),
                supply(port(IClock), object()),
            )
        ),
        (RunnerIngest, IIngestStores),
    ),
]

_EACH_GRAPH = pytest.mark.parametrize("selected", _GRAPHS, ids=lambda selected: selected.name)


class _Missing:
    pass


class _Needs:
    def __init__(self, missing: _Missing) -> None:
        self.missing = missing


def _plant_missing(registry: RecordingRegistry) -> None:
    registry.service(_Needs, lifetime=Lifetime.COMMAND)


def _plant_second_owner(registry: RecordingRegistry) -> None:
    registry.context(port(IClock), lifetime=Lifetime.COMMAND)


def _plant_process_lifetime(registry: RecordingRegistry) -> None:
    registry.service(_Missing, lifetime=Lifetime.PROCESS)


type Check = Callable[[RecordingRegistry, _Selected], list[str]]

_CHECKS: list[tuple[Check, Callable[[RecordingRegistry], None]]] = [
    (lambda graph, selected: graph_builds(graph, COMMAND_LIFETIMES, selected.values), _plant_missing),
    (lambda graph, _: duplicate_owners(graph), _plant_second_owner),
    (lambda graph, _: lifetime_violations(graph, COMMAND_LIFETIMES), _plant_process_lifetime),
]


@_EACH_GRAPH
@pytest.mark.parametrize(("check", "plant"), _CHECKS)
def test_each_command_graph_passes_each_check_and_fails_its_planted_violation(
    selected: _Selected, check: Check, plant: Callable[[RecordingRegistry], None]
) -> None:
    assert check(selected.graph(), selected) == []
    planted = selected.graph()
    plant(planted)
    assert check(planted, selected)


@_EACH_GRAPH
def test_each_command_graph_keeps_the_registration_rules(selected: _Selected) -> None:
    graph = selected.graph()
    rules = (
        alias_identity_violations,
        role_key_violations,
        default_factory_violations,
        typed_accessor_violations,
        legacy_registrations,
    )
    assert [problem for rule in rules for problem in rule(graph)] == []


@_EACH_GRAPH
def test_each_command_graph_composes_what_its_verb_resolves(selected: _Selected) -> None:
    keys = _keys(selected.graph())
    assert [key for key in selected.composed if key not in keys] == []


def test_only_the_ingest_root_composes_the_ingest_area() -> None:
    """The ingest area is named by ``src/blizzard/runner/cli/store_file_roots.py`` alone, beside its declaring
    ``src/blizzard/runner/wiring.py``, and composed only into the ingest's areas."""
    source = Path(runner_package.__file__).parent.parent
    naming = sorted(
        path.relative_to(source).as_posix()
        for path in source.rglob("*.py")
        if "register_runner_ingest" in path.read_text()
    )
    assert naming == ["runner/cli/store_file_roots.py", "runner/wiring.py"]
    ingest_area = {RunnerIngest} <= _keys(command_root.registered(INGEST_AREAS))
    assert ingest_area and RunnerIngest not in _keys(command_root.registered(RESET_AREAS))


def _keys(graph: RecordingRegistry) -> set[object]:
    return {entry.key for entry in graph.entries if entry.kind in OWNING or entry.kind is Kind.ALIAS}
