"""Chunk pause — the operator's per-chunk brake, orthogonal to detach.

Pause stamps a ``chunk.paused`` fact and resume a ``chunk.resumed``; newest-fact-wins, so a re-pause
after a resume derives ``paused`` again. A pause of a paused chunk, and a resume of one that is not, change nothing:
each writes no fact and no act. Pause **keeps the claim** — no route released, no epoch bumped.
Which statuses admit each is :data:`~winter_fleet.hub.domain.chunk.model.CHUNK_VERB_LEGALITY`'s
``PAUSE``/``RESUME`` rows."""

from __future__ import annotations

from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.clock import IClock
from winter_fleet.hub.domain.accountability.model import Actor, chunk_act, person_of
from winter_fleet.hub.domain.accountability.ports import IWriteActRepository
from winter_fleet.hub.domain.chunk.errors import ChunkNotFound
from winter_fleet.hub.domain.chunk.model import Chunk, ChunkFacts, ChunkVerb
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.lifecycle import IWriteChunkLifecycleRepository
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions, LockedTransaction


class ChunkNotPausable(Exception):
    """A pause targeted a chunk in a status pause can't touch ({done, stopped, delivering})."""

    def __init__(self, chunk_id: str, status: ChunkStatus) -> None:
        super().__init__(f"chunk {chunk_id} is {status.value}, not pausable")
        self.chunk_id = chunk_id
        self.status = status


def require_pausable(chunk_id: str, facts: ChunkFacts) -> None:
    """Refuse a pause outside :attr:`ChunkVerb.PAUSE`'s window with :class:`ChunkNotPausable`.

    Pinned by ``tests/unit/hub/domain/operations/test_operator_verb_rules.py``'s
    ``test_pause_is_a_brake_not_a_fence_an_open_decision_does_not_refuse_it``."""
    if not facts.admits(ChunkVerb.PAUSE):
        raise ChunkNotPausable(chunk_id, facts.status())


class PauseService:
    """Set or clear a chunk's operator pause brake without touching its route."""

    def __init__(
        self,
        *,
        lifecycle: IWriteChunkLifecycleRepository,
        facts: IReadChunkFactsRepository,
        acts: IWriteActRepository,
        transactions: IHubTransactions,
        clock: IClock,
    ) -> None:
        self._lifecycle = lifecycle
        self._facts = facts
        self._acts = acts
        self._clock = clock
        # ``bzh:store-exclusive-write``.
        self._transactions = transactions

    def pause(self, chunk: Chunk, *, by: Actor) -> int | None:
        """Append ``chunk.paused``; raises :class:`ChunkNotPausable` outside :attr:`ChunkVerb.PAUSE`'s window
        and :class:`ChunkNotFound` for a chunk gone under the lock.

        The status is re-derived under the row lock, so a status change since the caller's read is
        honored. Returns the freshly-written ``chunk_pause_facts.id``, or ``None`` for a chunk already paused."""
        with self._transactions.begin() as unit:
            transaction = unit.lock_chunks([chunk.chunk_id])
            facts = self._locked_facts(chunk, transaction)
            require_pausable(chunk.chunk_id, facts)
            if facts.open_pause() is not None:
                return None
            return self._record(chunk, paused=True, by=by, transaction=transaction)

    def resume(self, chunk: Chunk, *, by: Actor) -> int | None:
        """Append ``chunk.resumed`` — idempotent, never refused (:attr:`ChunkVerb.RESUME`); raises
        :class:`ChunkNotFound` for a chunk gone under the lock.

        Returns the freshly-written ``chunk_pause_facts.id``, or ``None`` for a chunk that is not paused."""
        with self._transactions.begin() as unit:
            transaction = unit.lock_chunks([chunk.chunk_id])
            if self._locked_facts(chunk, transaction).open_pause() is None:
                return None
            return self._record(chunk, paused=False, by=by, transaction=transaction)

    def _locked_facts(self, chunk: Chunk, transaction: LockedTransaction) -> ChunkFacts:
        facts = self._facts.load_facts(chunk.chunk_id, transaction=transaction)
        if facts is None:
            raise ChunkNotFound(chunk.chunk_id)
        return facts

    def _record(self, chunk: Chunk, *, paused: bool, by: Actor, transaction: LockedTransaction) -> int:
        """The pause fact and its act, in the one unit."""
        at = self._clock.now()
        fact_id = self._lifecycle.record_pause(
            chunk.chunk_id, paused=paused, by=person_of(by), at=at, transaction=transaction
        )
        act = chunk_act(by, "pause" if paused else "resume", chunk.chunk_id, chunk.project_id, at=at)
        self._acts.record(act, transaction=transaction)
        return fact_id
