"""Building a flow line — the one way any reader judges submissions against where their chunks stand, so a place a
surface shows is judged exactly as the driver judges a turn."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from winter_fleet.hub.domain.chunk.model import Chunk, ChunkFacts
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.delivery.flows import FlowLine, PollPolicy, Submission
from winter_fleet.hub.domain.delivery.node_defaults import LiveNodeDefaults
from winter_fleet.hub.domain.graph.model import IReadManyGraphs, Node
from winter_fleet.hub.domain.kernel.transactions import ReadTransaction


class FlowLineFactory:
    """Reads what a :class:`FlowLine` judges by — each submission's chunk's facts and its node's poll cadence — in a
    fixed number of batched reads, however many submissions it is handed. A node's unauthored cadence is the hub's
    node defaults, read once per line."""

    def __init__(
        self,
        *,
        facts: IReadChunkFactsRepository,
        record: IReadChunkRecordRepository,
        graphs: IReadManyGraphs,
        node_defaults: LiveNodeDefaults,
    ) -> None:
        self._facts = facts
        self._record = record
        self._graphs = graphs
        self._node_defaults = node_defaults

    def line(
        self,
        submissions: Sequence[Submission],
        *,
        turning: frozenset[str],
        transaction: ReadTransaction | None = None,
        known: Mapping[str, tuple[Chunk, ChunkFacts]] | None = None,
    ) -> FlowLine:
        """The line of ``submissions``, ``turning`` naming those with an open turn. A submission whose node its
        chunk's graph no longer holds polls at the hub's default cadence. ``known`` holds chunks, with their facts, the
        caller already read, so only the line's other chunks are read; every read joins ``transaction`` when one is
        given."""
        known = known or {}
        chunk_ids = sorted({sub.chunk_id for sub in submissions})
        unknown = [chunk_id for chunk_id in chunk_ids if chunk_id not in known]
        loaded = {
            **(self._facts.load_facts_for(unknown, transaction=transaction) if unknown else {}),
            **{chunk_id: facts for chunk_id, (_, facts) in known.items()},
        }
        nodes = self.nodes(
            chunk_ids, transaction=transaction, known={chunk_id: chunk for chunk_id, (chunk, _) in known.items()}
        )
        defaults = self._node_defaults.current()
        return FlowLine(
            submissions=tuple(submissions),
            facts={chunk_id: ChunkFacts.or_default(loaded.get(chunk_id)) for chunk_id in chunk_ids},
            policies={
                sub.submission_id: PollPolicy.of(nodes.get((sub.chunk_id, sub.node_id)), defaults)
                for sub in submissions
            },
            turning=turning,
        )

    def nodes(
        self,
        chunk_ids: Sequence[str],
        *,
        transaction: ReadTransaction | None = None,
        known: Mapping[str, Chunk] | None = None,
    ) -> dict[tuple[str, str], Node]:
        """Each named chunk's graph's nodes, by ``(chunk_id, node_id)``; a chunk in ``known`` is not read again."""
        if not chunk_ids:
            return {}
        known = known or {}
        unknown = [chunk_id for chunk_id in chunk_ids if chunk_id not in known]
        chunks = {
            **(self._record.get_many(unknown, transaction=transaction) if unknown else {}),
            **{chunk_id: chunk for chunk_id, chunk in known.items() if chunk_id in chunk_ids},
        }
        graphs = self._graphs.get_many(sorted({chunk.graph_id for chunk in chunks.values()}), transaction=transaction)
        return {
            (chunk.chunk_id, node.node_id): node
            for chunk in chunks.values()
            if (graph := graphs.get(chunk.graph_id)) is not None
            for node in graph.nodes
        }
