"""The worker ask/park repository seam.

:meth:`IReadAskRepository.parked_lease_ids` unions the leases parked on an unanswered question or an
operator pause. :func:`check_askable` says which asks are recorded. Which asks stay open:
:func:`ask_states`."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType
from typing import Protocol

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.ids import Id, IdPrefix
from winter_fleet.foundation.roles import domain_model
from winter_fleet.runner.events.publisher import IRunnerEventPublisher
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.leases.chunk_hold import ChunkHoldFacts, IReadChunkHolds
from winter_fleet.runner.leases.model import ParkResume
from winter_fleet.runner.leases.worker_lease import WorkerLease, WorkerVerb
from winter_fleet.runner.transactions import (
    IRunnerLockOwner,
    IRunnerTransactions,
    LockedRunnerTransaction,
    RunnerReadTransaction,
    RunnerTransaction,
    runner_lock,
)

__all__ = [
    "ASK_TRANSITIONS",
    "AskDuringRecovery",
    "AskOnClosedLease",
    "AskService",
    "AskState",
    "IReadAskRepository",
    "IWriteAskRepository",
    "OpenAsk",
    "QuestionPark",
    "ask_states",
    "check_askable",
    "newest_unforwarded",
    "open_asks_of",
]


@domain_model
@dataclass(frozen=True)
class OpenAsk:
    """The worker's local open-ask fact.

    ``question_id`` is runner-minted so the answer polls back by it; ``session_id`` is
    the dormant session the resume-with-answer targets."""

    lease_id: str
    chunk_id: str
    question_id: str
    question: str
    options: list[str]
    session_id: str | None
    asked_at: datetime
    harness_id: str | None = None

    @property
    def session(self) -> SessionReference | None:  # ast-grep-ignore: bzh:property-delegates
        if self.session_id is None:
            return None
        if self.harness_id is None:
            raise ValueError(f"ask on lease {self.lease_id} has session_id {self.session_id!r} but no harness_id")
        return SessionReference(self.harness_id, self.session_id)


@domain_model
@dataclass(frozen=True)
class QuestionPark:
    """A lease's park on a question — dormant, no live worker."""

    lease_id: str
    chunk_id: str
    question_id: str
    parked_at: datetime


class AskState(StrEnum):
    """Where one ask stands. Derived from facts, never stored (``bzh:facts-not-status``):
    unforwarded until a park fact names its question, forwarded until a park resume does."""

    UNFORWARDED = "unforwarded"
    FORWARDED = "forwarded"
    ANSWERED = "answered"
    SUPERSEDED = "superseded"


#: The states one ask may move to from each; only an unforwarded ask is superseded (:func:`ask_states`).
ASK_TRANSITIONS: Mapping[AskState, frozenset[AskState]] = MappingProxyType(
    {
        AskState.UNFORWARDED: frozenset({AskState.FORWARDED, AskState.SUPERSEDED}),
        AskState.FORWARDED: frozenset({AskState.ANSWERED}),
        AskState.ANSWERED: frozenset(),
        AskState.SUPERSEDED: frozenset(),
    }
)


class AskOnClosedLease(Exception):
    """The ask names a closed lease — the reference lease an open takeover holds, or one that is no longer the
    chunk's live lease."""


class AskDuringRecovery(Exception):
    """The ask's chunk has a binding recovery or release pending."""


def check_askable(worker: WorkerLease, facts: ChunkHoldFacts) -> None:
    """Pass when ``worker`` may record an ask against its chunk's hold ``facts``. The chunk's live lease is askable
    whatever it is doing; an ask against an open takeover's closed reference lease, or a lease no longer live,
    raises :class:`AskOnClosedLease`, as nothing would ever forward it. Otherwise a pending binding recovery or
    release raises :class:`AskDuringRecovery`."""
    lease_id = worker.lease.lease_id
    if not worker.accepts(WorkerVerb.ASK):
        raise AskOnClosedLease(
            f"lease {lease_id} is closed — an ask against a takeover's reference lease is never forwarded"
        )
    if facts.active_lease is None or facts.active_lease.lease_id != lease_id:
        raise AskOnClosedLease(f"lease {lease_id} is closed")
    if facts.recovery_pending:
        raise AskDuringRecovery(f"chunk {worker.lease.chunk_id} is recovering or releasing its binding")


def ask_states(
    asks_newest_first: Iterable[OpenAsk], *, forwarded: Iterable[str], answered: Iterable[str] = ()
) -> dict[str, AskState]:
    """Each ask's :class:`AskState` by question id: answered once a park resume names it, forwarded
    once a park fact does, else superseded when any newer ask on its lease exists — forwarded,
    answered, or not — else the lease's one unforwarded ask. A superseded ask stays superseded."""
    parked, resumed = set(forwarded), set(answered)
    seen: set[str] = set()
    states: dict[str, AskState] = {}
    for ask in asks_newest_first:
        if ask.question_id in resumed:
            states[ask.question_id] = AskState.ANSWERED
        elif ask.question_id in parked:
            states[ask.question_id] = AskState.FORWARDED
        elif ask.lease_id in seen:
            states[ask.question_id] = AskState.SUPERSEDED
        else:
            states[ask.question_id] = AskState.UNFORWARDED
        seen.add(ask.lease_id)
    return states


def open_asks_of(
    asks_newest_first: Iterable[OpenAsk], *, forwarded: Iterable[str], answered: Iterable[str] = ()
) -> list[OpenAsk]:
    """``asks_newest_first`` narrowed to the open ones — unforwarded or forwarded and unanswered,
    never superseded (:func:`ask_states`). Order is preserved."""
    asks = list(asks_newest_first)
    states = ask_states(asks, forwarded=forwarded, answered=answered)
    return [ask for ask in asks if states[ask.question_id] in (AskState.UNFORWARDED, AskState.FORWARDED)]


def newest_unforwarded(asks_newest_first: Iterable[OpenAsk], *, forwarded: Iterable[str]) -> OpenAsk | None:
    """One lease's ask to forward: its newest ask, while no park fact names it — an older
    unforwarded ask is superseded, so it is never forwarded behind a newer one."""
    newest = next(iter(asks_newest_first), None)
    return newest if newest is not None and newest.question_id not in set(forwarded) else None


class IReadAskRepository(Protocol):
    """Read-only ask/park queries."""

    def unforwarded_ask(self, lease_id: str) -> OpenAsk | None:
        """The lease's newest ask while no park fact names it (:func:`newest_unforwarded`).

        Once parked, the park fact references the question_id, so the same ask is not
        re-parked; a resumed worker that asks *again* mints a fresh question_id,
        returned anew."""
        ...

    def parked_lease_ids(self, *, transaction: RunnerReadTransaction | None = None) -> set[str]:
        """Leases dormant on a question **or an operator pause**, with no live worker
        ([ask-answer.md]). The pause half: ``src/winter_fleet/runner/throttle/pause.py``. Given a ``transaction``, read
        on it."""
        ...

    def ask_parked_lease_ids(self) -> set[str]:
        """Leases dormant on a question — a park fact with no later resume ([ask-answer.md]).

        The ask-park half of :meth:`parked_lease_ids`'s union."""
        ...

    def open_park(self, lease_id: str) -> QuestionPark | None:
        """The lease's open park (park fact, no resume), or None — its question_id."""
        ...

    def open_parks(self) -> dict[str, QuestionPark]:
        """:meth:`open_park` for every active lease in one read, keyed by lease id; a lease with
        no open park is absent (`bzh:bulk-reconstitution`)."""
        ...

    def open_asks(self, *, transaction: RunnerReadTransaction | None = None) -> list[OpenAsk]:
        """Every open ask (:func:`open_asks_of`), newest first."""
        ...


class IWriteAskRepository(IReadAskRepository, Protocol):
    """Read-write ask/park store — held only by the domain."""

    def record_ask(
        self,
        *,
        lease_id: str,
        chunk_id: str,
        question_id: str,
        question: str,
        options: list[str],
        asked_at: datetime,
        session: SessionReference | None = None,
        transaction: LockedRunnerTransaction,
    ) -> None:
        """Persist the worker's local open-ask fact on ``transaction``, which locks the runner's key. It judges nothing:
        :func:`check_askable` owns whether the ask is recorded."""
        ...

    def record_park(self, *, lease_id: str, chunk_id: str, question_id: str, parked_at: datetime) -> None:
        """Park a lease on a question — dormant, its env bindings held."""
        ...

    def record_park_resume(self, *, lease_id: str, question_id: str, resumed_at: datetime) -> None:
        """End a lease's park — the answer arrived and the session was resumed."""
        ...

    def record_answer_resume(
        self,
        park_resume: ParkResume,
        *,
        lease_id: str,
        chunk_id: str,
        resumed_at: datetime,
        transaction: RunnerTransaction,
    ) -> int:
        """End a lease's park on ``park_resume``'s question and buffer its ``answer.delivered`` receipt, both on
        ``transaction``, which locks the lease — the woken pid the caller writes there, the answered park and the
        receipt are one fact. Answers the receipt's outbox ``seq``."""
        ...


class AskService:
    """Composition-root-wired: the ask store, the chunk-hold reads, the runner's units and the key they lock, the
    clock, and the optional event publisher."""

    def __init__(
        self,
        store: IWriteAskRepository,
        holds: IReadChunkHolds,
        transactions: IRunnerTransactions,
        runner_id: str,
        clock: IClock,
        *,
        events: IRunnerEventPublisher | None = None,
    ) -> None:
        self._store = store
        self._holds = holds
        self._transactions = transactions
        self._runner_id = runner_id
        self._clock = clock
        self._events = events

    def record_ask(self, worker: WorkerLease, *, question: str, options: list[str]) -> str:
        """Record a worker's ask against its lease, minting the question id, or raise what :func:`check_askable`
        refuses it with. ``worker`` is already resolved by the caller (``bzh:domain-takes-objects``)."""
        lease = worker.lease
        question_id = Id.mint(IdPrefix.QUESTION, self._clock).value
        with self._transactions.begin() as unit:
            locked = unit.lock_set(keys=[runner_lock(self._runner_id)], leases=[lease.lease_id])
            check_askable(worker, self._holds.hold_facts(lease.chunk_id, transaction=locked))
            self._store.record_ask(
                lease_id=lease.lease_id,
                chunk_id=lease.chunk_id,
                question_id=question_id,
                question=question,
                options=options,
                session=lease.session,
                asked_at=self._clock.now(),
                transaction=locked,
            )
        if self._events is not None:
            self._events.publish_ask_changed(lease.lease_id, lease.chunk_id, question_id, cause="asked")
        return question_id


def ask_service(
    store: IWriteAskRepository,
    holds: IReadChunkHolds,
    transactions: IRunnerTransactions,
    runner: IRunnerLockOwner,
    clock: IClock,
    events: IRunnerEventPublisher | None,
) -> AskService:
    """An :class:`AskService` locking the key of the runner its scope serves, with its publisher passed, which its
    constructor defaults."""
    return AskService(store, holds, transactions, runner.runner_id, clock, events=events)
