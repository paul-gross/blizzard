"""The graphs one request has loaded, so a write route reifies each graph once."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from winter_fleet.hub.domain.graph.model import Graph, IReadGraphRepository


@dataclass
class RequestGraphs:
    """One request's graphs, held by id: an id already held loads nothing, any other loads once.

    The graph policy probes (``is_retired``, ``follow_latest``) reify nothing, so a caller reads them
    off :attr:`repository`."""

    repository: IReadGraphRepository
    held: dict[str, Graph] = field(default_factory=dict[str, Graph])

    @classmethod
    def holding(cls, repository: IReadGraphRepository, graph: Graph) -> RequestGraphs:
        """A resolver already holding ``graph``, which the request loaded itself."""
        return cls(repository, {graph.graph_id: graph})

    def get(self, graph_id: str) -> Graph | None:
        graph = self.held.get(graph_id)
        if graph is None:
            graph = self.repository.get(graph_id)
            if graph is not None:
                self.held[graph_id] = graph
        return graph

    def get_many(self, graph_ids: Sequence[str]) -> dict[str, Graph]:
        """Return requested graphs, loading unheld ids together."""
        missing = list(dict.fromkeys(g for g in graph_ids if g not in self.held))
        if missing:
            self.held.update(self.repository.get_many(missing))
        return {g: self.held[g] for g in graph_ids if g in self.held}

    def get_enabled_by_name(self, name: str) -> Graph | None:
        """The newest enabled graph of ``name``, its id probed before anything is loaded."""
        graph_id = self.repository.graph_id_of_enabled_name(name)
        return None if graph_id is None else self.get(graph_id)
