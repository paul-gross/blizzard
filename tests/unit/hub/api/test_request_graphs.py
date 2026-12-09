"""The request-scoped graph resolver's reuse decision (unit tier): a held graph is never loaded
again, by id or as the newest enabled mint of its name, and any other is loaded once."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, cast

from blizzard.hub.api.request_graphs import RequestGraphs
from blizzard.hub.domain.graph.model import Graph, IReadGraphRepository
from tests.support.completion_facts import DELIVERY, GRAPH


@dataclass
class _Graphs:
    """The two reads the resolver may make; any other port call is a missing attribute."""

    minted: dict[str, Graph] = field(default_factory=dict[str, Graph])
    newest: dict[str, str] = field(default_factory=dict[str, str])
    loads: list[str] = field(default_factory=list[str])

    def get(self, graph_id: str) -> Graph | None:
        self.loads.append(graph_id)
        return self.minted.get(graph_id)

    def graph_id_of_enabled_name(self, name: str, *, transaction: Any = None) -> str | None:
        return self.newest.get(name)


def _resolver(graphs: _Graphs, held: Graph = GRAPH) -> RequestGraphs:
    return RequestGraphs.holding(cast(IReadGraphRepository, cast(Any, graphs)), held)


def test_a_held_id_is_not_loaded() -> None:
    graphs = _Graphs()

    assert _resolver(graphs).get(GRAPH.graph_id) is GRAPH
    assert graphs.loads == []


def test_a_newest_same_name_id_equal_to_the_pin_answers_the_pin() -> None:
    graphs = _Graphs(newest={GRAPH.name: GRAPH.graph_id})

    assert _resolver(graphs).get_enabled_by_name(GRAPH.name) is GRAPH
    assert graphs.loads == []


def test_an_unheld_id_is_loaded_once_by_id_or_by_name() -> None:
    other = replace(DELIVERY, graph_id="gr_other", name="other")
    graphs = _Graphs(minted={other.graph_id: other}, newest={"other": other.graph_id})
    resolver = _resolver(graphs)

    assert resolver.get_enabled_by_name("other") is other
    assert resolver.get(other.graph_id) is other
    assert resolver.get_enabled_by_name("other") is other
    assert graphs.loads == [other.graph_id]


def test_a_name_with_no_enabled_mint_resolves_to_nothing_and_loads_nothing() -> None:
    graphs = _Graphs()

    assert _resolver(graphs).get_enabled_by_name("ghost") is None
    assert graphs.loads == []
