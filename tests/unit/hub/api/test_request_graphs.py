"""The request-scoped graph resolver's reuse decision (unit tier): a held graph is never loaded
again, by id or as the newest enabled mint of its name, and any other is loaded once."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, cast

from tests.support.completion_facts import DELIVERY, GRAPH
from winter_fleet.hub.api.request_graphs import RequestGraphs
from winter_fleet.hub.domain.graph.model import Graph, IReadGraphRepository


@dataclass
class _Graphs:
    """The two reads the resolver may make; any other port call is a missing attribute."""

    minted: dict[str, Graph] = field(default_factory=dict[str, Graph])
    newest: dict[str, str] = field(default_factory=dict[str, str])
    loads: list[str] = field(default_factory=list[str])
    batches: list[list[str]] = field(default_factory=list[list[str]])

    def get(self, graph_id: str) -> Graph | None:
        self.loads.append(graph_id)
        return self.minted.get(graph_id)

    def get_many(self, graph_ids: list[str]) -> dict[str, Graph]:
        self.batches.append(graph_ids)
        return {gid: self.minted[gid] for gid in graph_ids if gid in self.minted}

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


def test_get_many_reuses_held_graphs_and_batches_missing_ids() -> None:
    other = replace(DELIVERY, graph_id="gr_other")
    third = replace(DELIVERY, graph_id="gr_third")
    graphs = _Graphs(minted={other.graph_id: other, third.graph_id: third})
    resolver = _resolver(graphs)

    assert resolver.get_many([GRAPH.graph_id]) == {GRAPH.graph_id: GRAPH}
    assert graphs.batches == []
    assert resolver.get_many([GRAPH.graph_id, other.graph_id, third.graph_id, "gone", other.graph_id]) == {
        GRAPH.graph_id: GRAPH,
        other.graph_id: other,
        third.graph_id: third,
    }
    assert graphs.batches == [[other.graph_id, third.graph_id, "gone"]]
    assert resolver.get(other.graph_id) is other
    assert resolver.get_many([third.graph_id, other.graph_id]) == {third.graph_id: third, other.graph_id: other}
    assert len(graphs.batches) == 1
