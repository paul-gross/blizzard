"""Chunk deletion — the operator's withdrawal of an unacquired chunk's hub items, and
the chunk itself. A hub item and its chunk live and die together: deleting
the chunk withdraws every open ``hub:``-source pointer it holds, in one locked
transaction across the chunk, dependency, and item repositories.
Gated the same way grouping is: a paused or human-held chunk is refused too, not only a
runner-held one."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Protocol

from winter_fleet.foundation.chunk_status import ChunkDeleteRefusal, ChunkStatus
from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.work_items import WorkItemClosure
from winter_fleet.hub.domain.accountability.model import Actor, chunk_act, person_of
from winter_fleet.hub.domain.accountability.ports import IWriteActRepository
from winter_fleet.hub.domain.chunk.errors import ChunkNotFound
from winter_fleet.hub.domain.chunk.model import (
    PRE_CLAIM_STATUSES,
    Chunk,
    ChunkFacts,
    ChunkVerb,
    DependencyEdge,
    WorkRef,
    work_item_lock,
)
from winter_fleet.hub.domain.chunk.ports.dependencies import DEPENDENCIES_LOCK, IWriteChunkDependenciesRepository
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.record import IWriteChunkRecordRepository
from winter_fleet.hub.domain.kernel.hub_source import RESERVED_HUB_SOURCE_NAME
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions, LockedTransaction, Transaction


class IHubItemWithdrawals(Protocol):
    """The hub items a chunk delete withdraws: it reads their closures and withdraws the open ones, each under the
    item's :func:`~winter_fleet.hub.domain.chunk.model.work_item_lock`."""

    def closures(
        self, pointers: Sequence[WorkRef], *, transaction: Transaction | None = None
    ) -> Mapping[WorkRef, WorkItemClosure | None]:
        """Each existing item's closure, ``None`` for an open one, keyed by pointer; a missing item is omitted.
        Joins ``transaction`` when given."""
        ...

    def withdraw_open(self, pointer: WorkRef, *, at: datetime, transaction: LockedTransaction) -> None:
        """Write ``pointer``'s withdrawn closure unconditionally in ``transaction``, which must hold its
        :func:`~winter_fleet.hub.domain.chunk.model.work_item_lock` — the caller has re-read it open under that key."""
        ...


class ChunkNotDeletable(ValueError):
    """A delete targeted a chunk that is not free to be deleted."""

    def __init__(self, chunk_id: str, status: ChunkStatus) -> None:
        super().__init__(
            f"chunk {chunk_id} is {status.value} — deletion needs a chunk at "
            f"{' or '.join(sorted(s.value for s in PRE_CLAIM_STATUSES))}: "
            "no runner holding it, and no human hold or terminal on it either"
        )
        self.chunk_id = chunk_id
        self.status = status


class ChunkHasDependents(Exception):
    """A delete targeted a chunk that is a standing prerequisite for other chunks
    — refused, naming the dependents, rather than orphaning their edges."""

    def __init__(self, chunk_id: str, dependent_chunk_ids: list[str]) -> None:
        super().__init__(
            f"chunk {chunk_id} is a standing prerequisite for "
            f"{', '.join(dependent_chunk_ids)} and cannot be deleted while depended on"
        )
        self.chunk_id = chunk_id
        self.dependent_chunk_ids = dependent_chunk_ids


def dependent_chunk_ids(chunk_id: str, standing: Iterable[DependencyEdge]) -> list[str]:
    """The chunks a standing edge in ``standing`` names ``chunk_id`` as prerequisite for, sorted."""
    return sorted(e.dependent_chunk_id for e in standing if e.prerequisite_chunk_id == chunk_id)


def delete_refusal(facts: ChunkFacts, dependents: Sequence[str]) -> ChunkDeleteRefusal | None:
    """Why a delete would be refused, ``None`` when it would not: outside :attr:`ChunkVerb.DELETE`'s
    window first, then standing ``dependents`` (:func:`dependent_chunk_ids`) — the guard order
    :func:`require_deletable` raises in."""
    if not facts.admits(ChunkVerb.DELETE):
        return ChunkDeleteRefusal.STATUS
    if dependents:
        return ChunkDeleteRefusal.DEPENDENTS
    return None


def require_deletable(chunk_id: str, facts: ChunkFacts, standing: Iterable[DependencyEdge]) -> None:
    """Refuse a delete :func:`delete_refusal` refuses — :class:`ChunkNotDeletable` for the status,
    :class:`ChunkHasDependents` naming the dependents sorted for a standing prerequisite."""
    dependents = dependent_chunk_ids(chunk_id, standing)
    refusal = delete_refusal(facts, dependents)
    if refusal is ChunkDeleteRefusal.STATUS:
        raise ChunkNotDeletable(chunk_id, facts.status())
    if refusal is ChunkDeleteRefusal.DEPENDENTS:
        raise ChunkHasDependents(chunk_id, dependents)


class DeleteService:
    """Delete an unacquired chunk, withdrawing the hub items it holds."""

    def __init__(
        self,
        *,
        items: IHubItemWithdrawals,
        clock: IClock,
        facts: IReadChunkFactsRepository,
        record: IWriteChunkRecordRepository,
        dependencies: IWriteChunkDependenciesRepository,
        acts: IWriteActRepository,
        transactions: IHubTransactions,
    ) -> None:
        self._items = items
        self._clock = clock
        self._facts = facts
        self._record = record
        self._dependencies = dependencies
        self._acts = acts
        self._transactions = transactions

    def delete(self, chunk: Chunk, *, by: Actor) -> int:
        """Append ``chunk.deleted`` and withdraw every open ``hub:``-source item
        ``chunk`` holds, atomically. Raises :class:`ChunkNotFound` for one already
        grouped or deleted, :class:`ChunkNotDeletable` for one held or terminal, and
        :class:`ChunkHasDependents` for one a standing prerequisite for another chunk
        — every guard read taken fresh under the row lock. Each run declares the
        :func:`~winter_fleet.hub.domain.chunk.model.work_item_lock` of every hub ref it knows; a re-read naming one
        outside them runs the delete again over the union, having written nothing."""
        pointers = frozenset(_hub_refs(chunk))
        while True:
            outcome = self._delete(chunk, pointers, by=by)
            if isinstance(outcome, int):
                return outcome
            pointers = pointers | outcome

    def _delete(self, chunk: Chunk, pointers: frozenset[WorkRef], *, by: Actor) -> int | frozenset[WorkRef]:
        """One run of the delete's unit over ``pointers``: the deleted fact's id, or — writing nothing — the hub
        refs the re-read found outside the declared keys."""
        keys = sorted([DEPENDENCIES_LOCK, *(work_item_lock(p) for p in pointers)])
        with self._transactions.begin() as transaction:
            locked = transaction.lock_set(chunks=[chunk.chunk_id], keys=keys)
            facts = self._facts.load_facts(chunk.chunk_id, transaction=locked)
            if facts is None:
                raise ChunkNotFound(chunk.chunk_id)
            require_deletable(
                chunk.chunk_id, facts, self._dependencies.standing_edges_for(chunk.chunk_id, transaction=locked)
            )
            # Re-read fresh under the lock: a fold that landed a work ref onto this chunk
            # between the caller's own load and this lock must not have that ref survive
            # withdrawal because the write below still carries the caller's stale list.
            current = self._record.get(chunk.chunk_id, transaction=locked) or chunk
            held = _hub_refs(current)
            uncovered = frozenset(held) - pointers
            if uncovered:
                return uncovered
            closures = self._items.closures(held, transaction=locked)
            at = self._clock.now()
            deleted_id = self._record.record_deleted(chunk.chunk_id, by=person_of(by), at=at, transaction=locked)
            self._dependencies.release_outgoing(chunk.chunk_id, by=person_of(by), at=at, transaction=locked)
            for pointer in held:
                if pointer in closures and closures[pointer] is None:
                    self._items.withdraw_open(pointer, at=at, transaction=locked)
            self._acts.record(chunk_act(by, "delete", chunk.chunk_id, current.project_id, at=at), transaction=locked)
            return deleted_id


def _hub_refs(chunk: Chunk) -> list[WorkRef]:
    """``chunk``'s ``hub:``-source work refs, in its own order."""
    return [p for p in chunk.work_refs if p.source == RESERVED_HUB_SOURCE_NAME]
