"""The single seam every mutating chunk route publishes a ``chunk-changed`` frame through,
so every emit site enriches the frame the same way."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime

from blizzard.foundation.hub_event_types import ChunkChangeCause
from blizzard.foundation.roles import dto
from blizzard.hub.api.chunk_frames import ChunkFrameLoader
from blizzard.hub.api.request_graphs import RequestGraphs
from blizzard.hub.delivery.flow_driver import ITurnRunner
from blizzard.hub.domain.cadence.mint import MintedErrand
from blizzard.hub.domain.chunk.model import Chunk, ChunkChange, ChunkFacts
from blizzard.hub.domain.delivery.flows import Submission, Turn
from blizzard.hub.domain.graph.model import Graph
from blizzard.hub.domain.runners.route import Route


@dto
@dataclass(frozen=True)
class ChunkFrameState:
    """One chunk's fully-loaded post-write state — everything a ``chunk-changed`` frame's
    enrichment reads. A missing chunk or graph leaves ``from_graph`` as ``None``;
    ``route`` reflects the loader's route read, and ``runner_name`` is its runner's registered
    name — ``None`` with no route, or when the registry holds no such runner."""

    facts: ChunkFacts
    chunk: Chunk | None
    graph: Graph | None
    from_graph: Graph | None
    route: Route | None
    runner_name: str | None = None
    #: The runner a release freed the route of — the frame's runner when no route is left to name one.
    released_by: str | None = None

    @classmethod
    def load(cls, frames: ChunkFrameLoader, chunk_id: str) -> ChunkFrameState:
        """The singular reads a single-chunk write verb's ``publish`` issues."""
        facts = ChunkFacts.or_default(frames.facts.load_facts(chunk_id))
        return cls._enriched(frames, chunk_id, facts, frames.record.get(chunk_id), frames.graphs.get)

    @classmethod
    def after_write(
        cls, frames: ChunkFrameLoader, chunk: Chunk, before: ChunkFacts | None, graphs: RequestGraphs
    ) -> ChunkFrameState:
        """:meth:`load` for a caller holding the pre-write ``chunk``, its ``before`` facts and the
        request's ``graphs``, after a write that re-pins the record only by migrating: the record is
        re-read only when the post-write facts carry a migration ``before`` lacked, and a held graph
        is not loaded again. A chunk with no facts left is a bare state."""
        facts = frames.facts.load_facts(chunk.chunk_id)
        if facts is None:
            return cls(facts=ChunkFacts.or_default(None), chunk=None, graph=None, from_graph=None, route=None)
        known = {m.migration_id for m in ChunkFacts.or_default(before).migrations}
        migrated = any(m.migration_id not in known for m in facts.migrations)
        record = frames.record.get(chunk.chunk_id) if migrated else chunk
        return cls._enriched(frames, chunk.chunk_id, facts, record, graphs.get)

    @classmethod
    def _enriched(
        cls,
        frames: ChunkFrameLoader,
        chunk_id: str,
        facts: ChunkFacts,
        chunk: Chunk | None,
        graph_of: Callable[[str], Graph | None],
    ) -> ChunkFrameState:
        graph = graph_of(chunk.graph_id) if chunk is not None else None
        if chunk is None or graph is None:
            return cls(facts=facts, chunk=chunk, graph=graph, from_graph=None, route=None)

        off_pin = facts.transition_graph_off_pin(graph.graph_id)
        from_graph = graph_of(off_pin) if off_pin is not None else None

        route = frames.route.route_of(chunk_id)
        runner_name = frames.registry.names_for([route.runner_id]).get(route.runner_id) if route is not None else None
        return cls(facts=facts, chunk=chunk, graph=graph, from_graph=from_graph, route=route, runner_name=runner_name)


def load_frame_states(frames: ChunkFrameLoader, chunk_ids: Sequence[str]) -> dict[str, ChunkFrameState]:
    """`ChunkFrameState.load`'s batched sibling (`bzh:bulk-reconstitution`) — one snapshot per distinct
    requested id, with a bounded number of reads regardless of batch size."""
    ids = list(dict.fromkeys(chunk_ids))
    facts_by_id = frames.facts.load_facts_for(ids)
    chunks_by_id = frames.record.get_many(ids)

    graph_ids: set[str] = {chunk.graph_id for chunk in chunks_by_id.values()}
    for chunk_id in ids:
        facts = facts_by_id.get(chunk_id)
        transition = facts.newest_transition() if facts is not None else None
        if transition is not None and transition.graph_id is not None:
            graph_ids.add(transition.graph_id)
    graphs_by_id = frames.graphs.get_many(list(graph_ids))
    routes_by_id = frames.route.routes_for(ids)
    runner_names = frames.registry.names_for(route.runner_id for route in routes_by_id.values())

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
        )
    return states


@dataclass(frozen=True)
class ChunkChanged:
    """One mutating route's ``chunk-changed`` frame, held across the write it describes.

    Built before the write, so :attr:`prev_status` is a derivation over the facts as they
    stood then (``bzh:facts-not-status``), and published after."""

    frames: ChunkFrameLoader
    chunk_id: str
    prev_status: str | None
    #: The pre-write facts `before()` loaded, for a domain gate to reuse; unset from `of()`.
    facts: ChunkFacts | None = None

    @classmethod
    def before(cls, frames: ChunkFrameLoader, chunk_id: str) -> ChunkChanged:
        """The chunk's status right now, and the facts it derives from — ``status`` is
        ``None`` and ``facts`` unset when the chunk does not yet exist."""
        facts = frames.facts.load_facts(chunk_id)
        return cls(frames, chunk_id, None if facts is None else facts.status().value, facts)

    @classmethod
    def before_many(cls, frames: ChunkFrameLoader, chunk_ids: Sequence[str]) -> dict[str, ChunkChanged]:
        """`before`'s batched sibling (`bzh:bulk-reconstitution`) — one snapshot per
        distinct requested id, through the narrowed `status_facts_for`. A snapshot
        carries ``prev_status`` only: ``facts`` stays ``None`` so a narrowed projection is
        never reused as the wide one. An id the plural drops gets ``prev_status=None``,
        exactly as `before` does for a missing chunk."""
        ids = list(dict.fromkeys(chunk_ids))
        facts_by_id = frames.facts.status_facts_for(ids)
        result: dict[str, ChunkChanged] = {}
        for chunk_id in ids:
            facts = facts_by_id.get(chunk_id)
            result[chunk_id] = cls(frames, chunk_id, None if facts is None else facts.status().value)
        return result

    @classmethod
    def of(cls, frames: ChunkFrameLoader, chunk_id: str, *, prev_status: str | None) -> ChunkChanged:
        """A frame whose "before" the caller already holds — a mint, or facts already loaded."""
        return cls(frames, chunk_id, prev_status)

    def publish(
        self,
        *,
        cause: ChunkChangeCause | None,
        status: str | None = None,
        by: str | None = None,
        key: str | None = None,
        released_by: str | None = None,
        reason: str | None = None,
    ) -> ChunkFacts:
        """Publish the fully enriched frame, loading the post-write facts, chunk, and pinned
        graph, and return those facts. ``key`` names the durable fact just written, or
        ``None``. ``by`` (delete-route-only) still degrades a gone chunk to a bare
        ``{chunk_id, status}`` frame rather than raising. ``released_by`` names the runner a
        release just freed the route of, since the post-write state holds no route to name it;
        ``reason`` is that release's own."""
        state = ChunkFrameState.load(self.frames, self.chunk_id)
        if released_by is not None and state.route is None:
            names = self.frames.registry.names_for([released_by])
            state = replace(state, released_by=released_by, runner_name=names.get(released_by))
        return self.publish_from(state, cause=cause, status=status, by=by, key=key, reason=reason)

    def publish_from(
        self,
        state: ChunkFrameState,
        *,
        cause: ChunkChangeCause | None,
        status: str | None = None,
        by: str | None = None,
        key: str | None = None,
        reason: str | None = None,
    ) -> ChunkFacts:
        """`publish`'s sibling for a caller already holding the post-write state — loaded through
        `ChunkFrameState` or, for a batch, once for every touched chunk through `load_frame_states`."""
        facts = state.facts
        resolved_status = status if status is not None else facts.status().value
        project_id = state.chunk.project_id if state.chunk is not None else None
        if state.chunk is None or state.graph is None:
            self.frames.events.publish_chunk_changed(
                self.chunk_id,
                resolved_status,
                prev_status=self.prev_status,
                cause=cause,
                by=by,
                key=key,
                project_id=project_id,
            )
            return facts

        runner_id = state.route.runner_id if state.route is not None else state.released_by
        transition_from = transition_to = None
        if key is not None and key.startswith("transitions:"):
            fact = next((t for t in facts.transitions if f"transitions:{t.transition_id}" == key), None)
            if fact is not None and fact.graph_id is not None:
                graph = state.graph if state.graph.graph_id == fact.graph_id else self.frames.graphs.get(fact.graph_id)
                if graph is not None:
                    source = graph.node_by_id(fact.from_node_id) if fact.from_node_id else None
                    target = graph.node_by_id(fact.to_node_id)
                    transition_from = source.name if source else None
                    transition_to = "done" if fact.to_node_id == "done" else target.name if target else None
        change = ChunkChange.of(
            state.chunk,
            state.graph,
            facts,
            prev_status=self.prev_status,
            runner_id=runner_id,
            cause=cause,
            from_graph=state.from_graph,
        )
        self.frames.events.publish_chunk_changed(
            self.chunk_id,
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


@dataclass(frozen=True)
class AnnouncedTurns:
    """A tenant's turns, each announcing the ``chunk-changed`` frames of the move it routed: one frame per transition,
    escalation or migration the turn wrote, keyed and caused as the activity backfill keys and causes it; a keyless
    ``hub-advanced`` frame when the status moved with no new keyed fact; none for a turn that only waited."""

    frames: ChunkFrameLoader
    turns: ITurnRunner

    async def take(self, turn: Turn, submission: Submission) -> None:
        change = await asyncio.to_thread(ChunkChanged.before, self.frames, submission.chunk_id)
        await self.turns.take(turn, submission)
        await asyncio.to_thread(self._announce, change)

    def _announce(self, change: ChunkChanged) -> None:
        state = ChunkFrameState.load(self.frames, change.chunk_id)
        before = change.facts
        if before is not None:
            frames = new_keyed_frames(before, state.facts)
            if frames:
                for key, cause in frames:
                    change.publish_from(state, cause=cause, key=key)
                return
        moved = before is None or len(state.facts.transitions) != len(before.transitions)
        if moved or state.facts.status().value != change.prev_status:
            change.publish_from(state, cause="hub-advanced")


def new_keyed_frames(before: ChunkFacts, after: ChunkFacts) -> list[tuple[str, ChunkChangeCause]]:
    """The key and cause the activity backfill gives each transition, escalation or migration a turn newly wrote,
    in ``recorded_at`` order — so a live frame and its refetched row are one row."""
    seen_transitions = {t.transition_id for t in before.transitions}
    seen_escalations = {e.id for e in before.escalations}
    seen_migrations = {m.migration_id for m in before.migrations}
    found: list[tuple[datetime, str, ChunkChangeCause]] = []
    for t in after.transitions:
        if t.transition_id is not None and t.transition_id not in seen_transitions:
            found.append((t.recorded_at, f"transitions:{t.transition_id}", "hub-advanced"))
    for e in after.escalations:
        if e.id is not None and e.id not in seen_escalations:
            found.append((e.recorded_at, f"escalations:{e.id}", "escalated"))
    for m in after.migrations:
        if m.migration_id is not None and m.migration_id not in seen_migrations:
            found.append((m.recorded_at, f"chunk_migrations:{m.migration_id}", "migrated"))
    found.sort(key=lambda f: f[0])
    return [(key, cause) for _, key, cause in found]


def announce_minted(frames: ChunkFrameLoader, minted: MintedErrand) -> None:
    """Publish a committed cadence mint as a hand-started run's mint is published: its chunk's ``minted`` frame,
    and the queue's change, since the chunk joins a list."""
    chunk_id = minted.chunk.chunk_id
    ChunkChanged.of(frames, chunk_id, prev_status=None).publish(cause="minted", key=f"chunks:{chunk_id}")
    frames.events.publish_queue_changed()
