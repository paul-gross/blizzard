"""Chunk promotion — flip a not-ready chunk to ready.

Appending the ``chunk.promoted`` fact flips a chunk to ``ready``; facts append, status
derives (``bzh:facts-not-status``). Promotion also stamps an explicit queue position
in the same transaction — a crash lands both facts or neither, never a stale backlog
position outranking the tail stamp on restart."""

from __future__ import annotations

from collections.abc import Mapping

from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.clock import IClock
from winter_fleet.hub.domain.accountability.model import Actor, chunk_act
from winter_fleet.hub.domain.accountability.ports import IWriteActRepository
from winter_fleet.hub.domain.chunk.errors import ChunkNotFound
from winter_fleet.hub.domain.chunk.model import Chunk, ChunkFacts, ChunkVerb
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.queue import IWriteChunkQueueRepository, QueueList
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions, Transaction
from winter_fleet.hub.domain.operations.queue import (
    BOTH_LISTS,
    TAIL_PLACEMENT,
    Placement,
    ranking_lock_set,
    read_ranking,
    resolve_landing,
    write_positions,
)


class ChunkNotPromotable(Exception):
    """A promote targeted a never-promoted chunk outside :attr:`ChunkVerb.PROMOTE`'s window."""

    def __init__(self, chunk_id: str, status: ChunkStatus) -> None:
        super().__init__(f"chunk {chunk_id} is {status.value}, not promotable")
        self.chunk_id = chunk_id
        self.status = status


def is_promotable(facts: ChunkFacts) -> bool:
    """Whether a promote would write a promotion: the chunk is not currently promoted and
    :attr:`ChunkVerb.PROMOTE` is legal from its status."""
    return not facts.promoted and facts.admits(ChunkVerb.PROMOTE)


def promotion_writes(chunk_id: str, facts: ChunkFacts) -> bool:
    """Whether a promote writes, as :func:`is_promotable` decides: ``False`` replays one already
    standing — an already-promoted chunk writes nothing, at any status — and a never-promoted chunk
    outside :attr:`ChunkVerb.PROMOTE`'s window is refused with :class:`ChunkNotPromotable`."""
    if facts.promoted:
        return False
    if not is_promotable(facts):
        raise ChunkNotPromotable(chunk_id, facts.status())
    return True


def withheld_by_pause(facts_by_id: Mapping[str, ChunkFacts]) -> list[str]:
    """The paused chunks only a pause withholds from ``ready``
    (:meth:`~winter_fleet.hub.domain.chunk.model.ChunkFacts.is_ready_but_for_pause`) — they rank
    with the ready queue, at the explicit position they resume at."""
    return [chunk_id for chunk_id, facts in facts_by_id.items() if facts.is_ready_but_for_pause()]


def ready_members(
    record: IReadChunkRecordRepository,
    facts: IReadChunkFactsRepository,
    *,
    statuses: Mapping[str, ChunkStatus],
    transaction: Transaction | None = None,
) -> list[Chunk]:
    """The chunks the ``ready`` queue ranks: the ready chunks plus :func:`withheld_by_pause`'s.
    ``statuses`` is the caller's already-derived fleet statuses, read in ``transaction`` when one is
    given, as every read here then is."""
    candidates = record.list_ready(statuses=statuses, transaction=transaction)
    paused_ids = [chunk_id for chunk_id, status in statuses.items() if status is ChunkStatus.PAUSED]
    if paused_ids:
        withheld = withheld_by_pause(facts.status_facts_for(paused_ids, transaction=transaction))
        candidates = [*candidates, *record.get_many(withheld, transaction=transaction).values()]
    return candidates


class PromoteService:
    """Promote a not-ready chunk to ready — ``winter hub chunk promote``."""

    def __init__(
        self,
        *,
        record: IReadChunkRecordRepository,
        queue: IWriteChunkQueueRepository,
        facts: IReadChunkFactsRepository,
        acts: IWriteActRepository,
        transactions: IHubTransactions,
        clock: IClock,
    ) -> None:
        self._record = record
        self._queue = queue
        self._facts = facts
        self._acts = acts
        self._transactions = transactions
        self._clock = clock

    def promote(self, chunk: Chunk, *, by: Actor, placement: Placement = TAIL_PLACEMENT) -> int | None:
        """Append the ``chunk.promoted`` fact and stamp an explicit ready-queue position, in one
        unit, as :func:`promotion_writes` decides over the chunk's facts read in it: ``None`` for a
        replay on a currently promoted chunk, :class:`ChunkNotPromotable` for a terminal one,
        :class:`ChunkNotFound` for a chunk gone; otherwise stamps the landing
        :func:`~winter_fleet.hub.domain.operations.queue.resolve_landing` resolves — the tail, the top, or
        right after ``placement``'s anchor — and returns the fresh ``chunk_promoted.id``.

        The unit locks the chunk, the anchor, and both lists' rankings — the chunk leaves one and joins
        the other — before any read, so the landing ranks the queue as it stands when the promote
        commits (``bzh:write-reestablishes-read``); a refusal commits nothing, the renormalization a
        spent gap needs included."""
        with self._transactions.begin() as transaction:
            locked = ranking_lock_set(transaction, BOTH_LISTS, [chunk.chunk_id, placement.after_chunk_id])
            facts = self._facts.load_facts(chunk.chunk_id, transaction=locked)
            if facts is None:
                raise ChunkNotFound(chunk.chunk_id)
            if not promotion_writes(chunk.chunk_id, facts):
                return None
            statuses = self._facts.load_live_statuses(transaction=locked)
            candidates = ready_members(self._record, self._facts, statuses=statuses, transaction=locked)
            landing = resolve_landing(
                read_ranking(self._queue, candidates, transaction=locked),
                QueueList.READY,
                candidates,
                chunk_id=chunk.chunk_id,
                placement=placement,
                statuses=statuses,
            )
            now = self._clock.now()
            if landing.renormalized:
                write_positions(self._queue, QueueList.READY, landing.renormalized, at=now, transaction=locked)
            promoted_id = self._queue.record_promote_with_position(
                chunk.chunk_id, position=landing.position, at=now, transaction=locked
            )
            self._acts.record(chunk_act(by, "promote", chunk.chunk_id, chunk.project_id, at=now), transaction=locked)
            return promoted_id
