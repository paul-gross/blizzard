"""Resolving the graphs a chunk request names and the names a chunk read renders."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from typing import Protocol

from winter_fleet.hub.api import problems_admin
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.domain.graph.model import Graph, GraphSummary, IReadGraphRepository
from winter_fleet.hub.domain.kernel.transactions import ReadTransaction


def graph_by_ref(graphs: IReadGraphRepository, ref: str) -> Graph:
    """The graph a request names, by id or by name — a name resolving to its newest enabled mint.

    404 when neither does: a name whose every mint is retired reads as unknown here,
    while a retired graph named by id resolves and is refused by the domain instead."""
    graph = graphs.get(ref) or graphs.get_enabled_by_name(ref)
    if graph is None:
        raise ProblemHTTPException(partial(problems_admin.graph_not_found_problem, f"unknown graph {ref}"))
    return graph


class GraphNaming(Protocol):
    """The names a chunk read renders its graphs and nodes under."""

    def graph_name(self, graph_id: str | None) -> str | None: ...

    def entry_node_id(self, graph_id: str | None) -> str | None: ...

    def created_at(self, graph_id: str | None) -> datetime | None: ...

    def node_name(self, graph_id: str | None, node_id: str | None) -> str | None: ...


class ResolvedGraphNames:
    """:class:`GraphNaming` over summaries and node names already read: an id they do not hold names nothing."""

    def __init__(
        self, summaries: Mapping[str, GraphSummary | None], node_names: Mapping[str, Mapping[str, str]]
    ) -> None:
        self._summaries = summaries
        self._node_names = node_names

    def graph_name(self, graph_id: str | None) -> str | None:
        summary = self._summaries.get(graph_id) if graph_id is not None else None
        return summary.name if summary is not None else None

    def entry_node_id(self, graph_id: str | None) -> str | None:
        summary = self._summaries.get(graph_id) if graph_id is not None else None
        return summary.entry_node_id if summary is not None else None

    def created_at(self, graph_id: str | None) -> datetime | None:
        summary = self._summaries.get(graph_id) if graph_id is not None else None
        return summary.created_at if summary is not None else None

    def node_name(self, graph_id: str | None, node_id: str | None) -> str | None:
        if graph_id is None or node_id is None:
            return None
        return self._node_names.get(graph_id, {}).get(node_id)


@dataclass
class GraphNames:
    """The graph summaries and node names one read resolves, primed in bulk and
    memoised by id — backed by :class:`IReadGraphRepository`'s narrow
    projections; only :meth:`graph` reifies a full :class:`Graph`, primed apart by
    :meth:`prime_graphs`. An id nothing primed still resolves lazily, one graph at a
    time, the first time it's asked for."""

    graphs: IReadGraphRepository
    #: The unit every read here joins, when the caller holds one.
    transaction: ReadTransaction | None = None
    _summaries: dict[str, GraphSummary | None] = field(default_factory=lambda: {})
    _node_names: dict[str, dict[str, str]] = field(default_factory=lambda: {})
    _graphs: dict[str, Graph | None] = field(default_factory=lambda: {})
    _resolved: ResolvedGraphNames = field(init=False)

    def __post_init__(self) -> None:
        self._resolved = ResolvedGraphNames(self._summaries, self._node_names)

    def prime(self, graph_ids: Iterable[str | None]) -> None:
        """Resolve every id in ``graph_ids`` not already resolved, through one
        ``load_graph_summaries`` call and one ``load_node_names`` call, so a fleet's or a
        chunk's distinct graphs are read once each regardless of caller count. ``None``
        entries (an unset pin) are dropped, not looked up."""
        unresolved = sorted({graph_id for graph_id in graph_ids if graph_id is not None} - self._summaries.keys())
        if not unresolved:
            return
        summaries = self.graphs.load_graph_summaries(unresolved, transaction=self.transaction)
        node_names = self.graphs.load_node_names(unresolved, transaction=self.transaction)
        for graph_id in unresolved:
            self._summaries[graph_id] = summaries.get(graph_id)
            self._node_names[graph_id] = node_names.get(graph_id, {})

    def prime_graphs(self, graph_ids: Iterable[str | None]) -> None:
        """Reify every graph in ``graph_ids`` not already reified, through one ``get_many`` call."""
        unresolved = sorted({graph_id for graph_id in graph_ids if graph_id is not None} - self._graphs.keys())
        if not unresolved:
            return
        graphs = self.graphs.get_many(unresolved, transaction=self.transaction)
        for graph_id in unresolved:
            self._graphs[graph_id] = graphs.get(graph_id)

    def summaries(self) -> dict[str, GraphSummary]:
        """Every summary resolved so far, by graph id; an id that resolved to no graph is absent."""
        return {graph_id: summary for graph_id, summary in self._summaries.items() if summary is not None}

    def node_names(self) -> dict[str, dict[str, str]]:
        """Every graph's node names resolved so far, by graph id."""
        return {graph_id: dict(names) for graph_id, names in self._node_names.items()}

    def graph(self, graph_id: str | None) -> Graph | None:
        """``graph_id`` reified in full — nodes and edges — or ``None`` when it is unknown."""
        if graph_id is None:
            return None
        if graph_id not in self._graphs:
            self.prime_graphs([graph_id])
        return self._graphs[graph_id]

    def _primed(self, graph_id: str | None) -> ResolvedGraphNames:
        """The memo as resolved names, ``graph_id`` primed into it first when it is not yet."""
        if graph_id is not None and graph_id not in self._summaries:
            self.prime([graph_id])
        return self._resolved

    def graph_name(self, graph_id: str | None) -> str | None:
        return self._primed(graph_id).graph_name(graph_id)

    def entry_node_id(self, graph_id: str | None) -> str | None:
        return self._primed(graph_id).entry_node_id(graph_id)

    def created_at(self, graph_id: str | None) -> datetime | None:
        return self._primed(graph_id).created_at(graph_id)

    def node_name(self, graph_id: str | None, node_id: str | None) -> str | None:
        """``node_id``'s human name *in the graph that named it* — ``None`` when
        either is unresolvable, so a step from a graph since deleted degrades to its raw id."""
        if node_id is None:
            return None
        return self._primed(graph_id).node_name(graph_id, node_id)
