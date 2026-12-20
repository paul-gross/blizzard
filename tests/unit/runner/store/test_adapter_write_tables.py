"""Which tables an adapter's own write statements name: the served-projects answer and the host lane each write only
their own area's, leaving the identity row's marker and the attempt row to the stores that own them."""

from __future__ import annotations

import ast
import inspect
from types import ModuleType

import pytest

from winter_fleet.runner.store.internal import host_lane_store, projects_answer_store

_WRITE_VERBS = frozenset({"insert", "update", "delete"})


def _written_tables(source: str) -> set[str]:
    """Every table name a write statement in ``source`` targets: ``table.insert()``, ``store.insert(table)`` and
    ``insert(table)`` alike, for each write verb."""
    written: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name) and node.func.id in _WRITE_VERBS:
            written.update(arg.id for arg in node.args if isinstance(arg, ast.Name))
        elif isinstance(node.func, ast.Attribute) and node.func.attr in _WRITE_VERBS:
            if isinstance(node.func.value, ast.Name) and not node.args:
                written.add(node.func.value.id)
            written.update(arg.id for arg in node.args if isinstance(arg, ast.Name))
    return written


@pytest.mark.parametrize(
    ("module", "owned", "foreign"),
    [
        (projects_answer_store, {"hub_served_projects"}, "runner_identity"),
        (host_lane_store, {"host_outbound_buffer", "host_high_water_seen"}, "external_usage_samples"),
    ],
)
def test_an_adapter_writes_only_its_own_areas_tables(module: ModuleType, owned: set[str], foreign: str) -> None:
    written = _written_tables(inspect.getsource(module))
    assert foreign not in written
    assert written == owned


def test_the_scan_sees_both_statement_shapes_and_skips_reads() -> None:
    source = (
        "def f(store, conn):\n"
        "    store.update(runner_identity).values(at=1)\n"
        "    external_usage_samples.insert().values()\n"
        "    delete(host_outbound_buffer)\n"
        "    store.select(leases)\n"
    )
    assert _written_tables(source) == {"runner_identity", "external_usage_samples", "host_outbound_buffer"}
