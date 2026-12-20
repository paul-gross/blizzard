"""The permits verb's composed areas: its own registrations beside the shared ones, building with no second owner
(unit tier)."""

# exemplar: bzh:dependency-injection — a verb's own services are registered in its ``<verb>_wiring.py``, composed after
# the shared client areas.

from __future__ import annotations

from typing import cast

from exemplar.hub.cli import permits_wiring
from exemplar.hub.cli.permits import permits
from tests.support.container_guards import duplicate_owners, graph_builds
from tests.support.recorded_graphs import RecordedGraph
from winter_fleet.cli import wiring as cli_shared
from winter_fleet.cli.command_root import registered
from winter_fleet.foundation.registry.interface import port
from winter_fleet.foundation.registry.internal.translation import COMMAND_LIFETIMES
from winter_fleet.foundation.registry.scopes import ScopeValues, supply
from winter_fleet.hub.cli import wiring as hub_client


def _graph() -> RecordedGraph:
    areas = permits.areas()
    recorded = registered(areas)
    contexts = ScopeValues(
        tuple(
            supply(port(cast("type[object]", entry.key)), object())
            for entry in recorded.entries
            if entry.kind.name == "CONTEXT"
        )
    )
    return RecordedGraph("permits", lambda: registered(areas), COMMAND_LIFETIMES, contexts)


def test_the_verb_composes_the_shared_and_hub_client_areas_then_its_own() -> None:
    assert permits.areas() == [cli_shared.register, hub_client.register, permits_wiring.register]


def test_the_composed_graph_builds_with_no_second_owner() -> None:
    graph = _graph()
    assert graph_builds(graph.record(), graph.lifetimes, graph.values) == []
    assert duplicate_owners(graph.record()) == []
