"""Chunk completion — the operator's manual closure of a chunk, reachable from any non-``done``
status including ``stopped``. Appends the ``chunk.completed`` fact (its precedence over a stop is
``ChunkFacts.status``'s, ``bzh:facts-not-status``) and releases any live route and closes ``completed``
each flow submission waiting its turn in the same store transaction. Idempotent by no-op: an already-``done``
chunk writes no second fact and is never refused."""

from __future__ import annotations

from collections.abc import Callable

from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.clock import IClock
from winter_fleet.hub.domain.accountability.model import Actor, chunk_act, person_of
from winter_fleet.hub.domain.accountability.ports import IWriteActRepository
from winter_fleet.hub.domain.chunk.errors import ChunkNotFound
from winter_fleet.hub.domain.chunk.event_log import EventLogService, close_skipped_events
from winter_fleet.hub.domain.chunk.flow_writes import LeverWrite, waiting
from winter_fleet.hub.domain.chunk.model import Chunk, ChunkFacts, decide_close_enqueue
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.flow_submissions import IReadChunkFlowSubmissions
from winter_fleet.hub.domain.chunk.ports.lifecycle import IWriteChunkLifecycleRepository
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions


def is_completion_replay(facts: ChunkFacts) -> bool:
    """Whether a completion would replay one already standing: at ``done`` it writes nothing."""
    return facts.status() is ChunkStatus.DONE


class CompleteService:
    """Manually complete a chunk, from any non-``done`` status — ``winter hub chunk done``."""

    def __init__(
        self,
        *,
        lifecycle: IWriteChunkLifecycleRepository,
        submissions: IReadChunkFlowSubmissions,
        facts: IReadChunkFactsRepository,
        record: IReadChunkRecordRepository,
        transactions: IHubTransactions,
        clock: IClock,
        closer_available: Callable[[str], bool],
        acts: IWriteActRepository,
        events: EventLogService,
    ) -> None:
        self._lifecycle = lifecycle
        self._submissions = submissions
        self._facts = facts
        self._record = record
        self._events = events
        self._acts = acts
        self._clock = clock
        self._closer_available = closer_available
        # ``bzh:store-exclusive-write``.
        self._transactions = transactions

    def complete(self, chunk: Chunk, *, by: Actor) -> LeverWrite | None:
        """Append ``chunk.completed``, release the chunk's live route, and close ``completed`` each of its
        flow submissions waiting its turn, atomically; a submission mid-turn closes at its turn's end. Takes the
        loaded chunk (``bzh:domain-takes-objects``); the already-``done`` guard is re-derived fresh under the row
        lock (``bzh:store-exclusive-write``), so a concurrent completion cannot land a second fact past a stale read.
        A no-op on an already-``done`` chunk — returns ``None``; otherwise the fresh ``chunk_completed.id`` and the
        ``withdrawn`` flow facts, for the caller to announce once committed; the close-skip events it wrote are
        published here, once the unit has committed. Raises :class:`ChunkNotFound` for a chunk gone under the lock.
        ``at`` is stamped from the injected clock after the row lock is taken, never before it."""
        with self._transactions.begin() as unit:
            transaction = unit.lock_chunks([chunk.chunk_id])
            facts = self._facts.load_facts(chunk.chunk_id, transaction=transaction)
            if facts is None:
                raise ChunkNotFound(chunk.chunk_id)
            if is_completion_replay(facts):
                return None
            current = self._record.get(chunk.chunk_id, transaction=transaction)
            if current is None:
                raise ChunkNotFound(chunk.chunk_id)
            open_submissions = self._submissions.open_flow_submissions(chunk.chunk_id, transaction=transaction)
            at = self._clock.now()
            written = self._lifecycle.record_completion(
                chunk.chunk_id,
                by=person_of(by),
                at=at,
                close_decision=decide_close_enqueue(current.work_refs, self._closer_available),
                waiting=waiting(open_submissions),
                transaction=transaction,
            )
            self._acts.record(
                chunk_act(by, "complete", chunk.chunk_id, current.project_id, at=at), transaction=transaction
            )
        self._events.publish(*close_skipped_events(written.close_skipped, chunk=chunk))
        return written
