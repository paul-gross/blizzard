"""One tenant's ``chunk-changed`` frame loader: the reads a frame is enriched from, and the broker it is published
on."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from winter_fleet.foundation.hub_event_types import ChunkChangeCause
from winter_fleet.foundation.roles import dto
from winter_fleet.hub.api.request_graphs import RequestGraphs
from winter_fleet.hub.domain.chunk.model import Chunk, ChunkChange, ChunkFacts
from winter_fleet.hub.domain.chunk.ports.dependencies import IReadChunkDependenciesRepository
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.chunk.ports.route import IReadChunkRouteRepository
from winter_fleet.hub.domain.graph.model import Graph, IReadGraphRepository
from winter_fleet.hub.domain.runners.registration import IReadRunnerRegistry
from winter_fleet.hub.domain.runners.route import Route
from winter_fleet.hub.events.broker import EventBroker


@dto
@dataclass(frozen=True)
class ChunkFrameState:
    """One chunk's fully-loaded post-write state — everything a ``chunk-changed`` frame's
    enrichment reads. A missing chunk or graph leaves ``from_graph`` as ``None``;
    ``route`` reflects the loader's route read, and ``runner_name`` is its runner's registered
    name — ``None`` with no route, or when the registry holds no such runner. ``graphs`` holds every
    graph the chunk's pin and its loaded transitions name, by id; an id absent from it names a gone graph."""

    facts: ChunkFacts
    chunk: Chunk | None
    graph: Graph | None
    from_graph: Graph | None
    route: Route | None
    runner_name: str | None = None
    #: The runner a release freed the route of — the frame's runner when no route is left to name one.
    released_by: str | None = None
    graphs: Mapping[str, Graph] = field(default_factory=dict[str, Graph])


class ChunkFrameLoader:
    """One tenant's ``chunk-changed`` frames: loads a chunk's post-write state from its facts, record and route, its
    graphs, and its runner's registered name, and publishes the enriched frame and the queue's change."""

    def __init__(
        self,
        facts: IReadChunkFactsRepository,
        record: IReadChunkRecordRepository,
        route: IReadChunkRouteRepository,
        graphs: IReadGraphRepository,
        registry: IReadRunnerRegistry,
        dependencies: IReadChunkDependenciesRepository,
        events: EventBroker,
    ) -> None:
        self._facts = facts
        self._record = record
        self._route = route
        self._graphs = graphs
        self._registry = registry
        self._dependencies = dependencies
        self._events = events

    def facts_of(self, chunk_id: str) -> ChunkFacts | None:
        """The chunk's facts right now, or ``None`` when it does not exist."""
        return self._facts.load_facts(chunk_id)

    def status_facts_for(self, chunk_ids: Sequence[str]) -> Mapping[str, ChunkFacts]:
        """Each chunk's facts narrowed to what its status derives from; an id with no chunk is absent."""
        return self._facts.status_facts_for(list(chunk_ids))

    def runner_names(self, runner_ids: Iterable[str]) -> Mapping[str, str]:
        """Each registered runner's name, by id."""
        return self._registry.names_for(runner_ids)

    def state(self, chunk_id: str) -> ChunkFrameState:
        """The singular reads a single-chunk write verb's ``publish`` issues."""
        facts = ChunkFacts.or_default(self._facts.load_facts(chunk_id))
        chunk = self._record.get(chunk_id)
        held = self._graphs.get_many(_graph_ids_of(chunk, facts)) if chunk is not None else {}
        return self._enriched(chunk_id, facts, chunk, held)

    def state_after_write(self, chunk: Chunk, graphs: RequestGraphs) -> ChunkFrameState:
        """:meth:`state` reusing the caller's ``chunk`` and ``graphs``. The record is re-read when the
        post-write facts' newest migration pins another graph than ``chunk`` does, however early
        ``chunk`` was read. A chunk with no facts left is a bare state."""
        facts = self._facts.load_facts(chunk.chunk_id)
        if facts is None:
            bare = ChunkFacts.or_default(None)
            return ChunkFrameState(facts=bare, chunk=None, graph=None, from_graph=None, route=None)
        migration = facts.newest_migration()
        repinned = migration is not None and migration.to_graph_id != chunk.graph_id
        record = self._record.get(chunk.chunk_id) if repinned else chunk
        held = graphs.get_many(_graph_ids_of(record, facts)) if record is not None else {}
        return self._enriched(chunk.chunk_id, facts, record, held)

    def _enriched(
        self, chunk_id: str, facts: ChunkFacts, chunk: Chunk | None, held: Mapping[str, Graph]
    ) -> ChunkFrameState:
        graph = held.get(chunk.graph_id) if chunk is not None else None
        if chunk is None or graph is None:
            return ChunkFrameState(facts=facts, chunk=chunk, graph=graph, from_graph=None, route=None)

        off_pin = facts.transition_graph_off_pin(graph.graph_id)
        from_graph = held.get(off_pin) if off_pin is not None else None

        route = self._route.route_of(chunk_id)
        runner_name = self._registry.names_for([route.runner_id]).get(route.runner_id) if route is not None else None
        return ChunkFrameState(
            facts=facts,
            chunk=chunk,
            graph=graph,
            from_graph=from_graph,
            route=route,
            runner_name=runner_name,
            graphs=held,
        )

    def states(self, chunk_ids: Sequence[str]) -> dict[str, ChunkFrameState]:
        """:meth:`state`'s batched sibling (`bzh:bulk-reconstitution`) — one snapshot per distinct
        requested id, with a bounded number of reads regardless of batch size."""
        ids = list(dict.fromkeys(chunk_ids))
        facts_by_id = self._facts.load_facts_for(ids)
        chunks_by_id = self._record.get_many(ids)

        graph_ids: dict[str, None] = {}
        for chunk_id, chunk in chunks_by_id.items():
            graph_ids.update(dict.fromkeys(_graph_ids_of(chunk, ChunkFacts.or_default(facts_by_id.get(chunk_id)))))
        graphs_by_id = self._graphs.get_many(list(graph_ids))
        routes_by_id = self._route.routes_for(ids)
        runner_names = self._registry.names_for(route.runner_id for route in routes_by_id.values())

        states: dict[str, ChunkFrameState] = {}
        for chunk_id in ids:
            facts = ChunkFacts.or_default(facts_by_id.get(chunk_id))
            chunk = chunks_by_id.get(chunk_id)
            graph = graphs_by_id.get(chunk.graph_id) if chunk is not None else None
            from_graph = None
            if chunk is not None and graph is not None:
                off_pin = facts.transition_graph_off_pin(graph.graph_id)
                from_graph = graphs_by_id.get(off_pin) if off_pin is not None else None
            route = routes_by_id.get(chunk_id)
            states[chunk_id] = ChunkFrameState(
                facts=facts,
                chunk=chunk,
                graph=graph,
                from_graph=from_graph,
                route=route,
                runner_name=runner_names.get(route.runner_id) if route is not None else None,
                graphs=(
                    {gid: graphs_by_id[gid] for gid in _graph_ids_of(chunk, facts) if gid in graphs_by_id}
                    if chunk is not None
                    else {}
                ),
            )
        return states

    def publish(
        self,
        chunk_id: str,
        state: ChunkFrameState,
        *,
        prev_status: str | None,
        cause: ChunkChangeCause | None,
        status: str | None = None,
        by: str | None = None,
        key: str | None = None,
        reason: str | None = None,
    ) -> ChunkFacts:
        """Publish ``chunk_id``'s frame enriched from ``state`` and return its facts; a gone chunk or graph degrades
        to a bare ``{chunk_id, status}`` frame, a gone chunk's still touching the project it was in. ``key`` names the
        durable fact just written, or ``None``."""
        facts = state.facts
        resolved_status = status if status is not None else facts.status().value
        project_id = state.chunk.project_id if state.chunk is not None else None
        if state.chunk is None or state.graph is None:
            self._events.publish_chunk_changed(
                chunk_id,
                resolved_status,
                prev_status=prev_status,
                cause=cause,
                by=by,
                key=key,
                project_id=project_id,
                gone_from=self._record.projects_of([chunk_id]).get(chunk_id) if state.chunk is None else None,
            )
            return facts

        runner_id = state.route.runner_id if state.route is not None else state.released_by
        transition_from = transition_to = None
        if key is not None and key.startswith("transitions:"):
            fact = next((t for t in facts.transitions if f"transitions:{t.transition_id}" == key), None)
            if fact is not None and fact.graph_id is not None:
                graph = state.graphs.get(fact.graph_id)
                if graph is not None:
                    source = graph.node_by_id(fact.from_node_id) if fact.from_node_id else None
                    target = graph.node_by_id(fact.to_node_id)
                    transition_from = source.name if source else None
                    transition_to = "done" if fact.to_node_id == "done" else target.name if target else None
        change = ChunkChange.of(
            state.chunk,
            state.graph,
            facts,
            prev_status=prev_status,
            runner_id=runner_id,
            cause=cause,
            from_graph=state.from_graph,
        )
        self._events.publish_chunk_changed(
            chunk_id,
            resolved_status,
            prev_status=change.prev_status,
            prev_node=change.prev_node,
            node=change.node,
            transition_from=transition_from,
            transition_to=transition_to,
            runner_id=change.runner_id,
            runner_name=state.runner_name if change.runner_id is not None else None,
            cause=cause,  # change.cause is a widened `str | None` (`bzh:domain-core` — the
            # domain stays events-layer-free); this module already holds the typed value.
            graph_id=change.graph_id,
            by=by,
            key=key,
            reason=reason,
            project_id=project_id,
        )
        return facts

    def publish_dependents(self, chunk_id: str) -> None:
        """Publish a frame for each chunk waiting on ``chunk_id``, whose blocked marking just changed though no fact or
        status of its own did — so the frame names no cause."""
        edges = self._dependencies.standing_edges_for(chunk_id)
        dependents = [edge.dependent_chunk_id for edge in edges if edge.prerequisite_chunk_id == chunk_id]
        for dependent_id, state in self.states(dependents).items():
            if state.chunk is not None:
                self.publish(dependent_id, state, prev_status=state.facts.status().value, cause=None)


def _graph_ids_of(chunk: Chunk, facts: ChunkFacts) -> list[str]:
    """The chunk's pinned graph id, then every graph id its loaded transitions name, each once."""
    ids = dict.fromkeys([chunk.graph_id])
    ids.update(dict.fromkeys(t.graph_id for t in facts.transitions if t.graph_id is not None))
    return list(ids)
