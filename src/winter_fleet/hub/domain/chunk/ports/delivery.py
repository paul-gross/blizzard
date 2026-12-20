"""The chunk-delivery repository seam — the landed-row count, the pending
close-intent tail a delivered chunk leaves behind."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.chunk.close_read import CloseAttempt, CloseClosure, CloseIntent
from winter_fleet.hub.domain.chunk.delivery_read import LandingFact
from winter_fleet.hub.domain.chunk.model import CloseEnqueueDecision, PendingCloseIntent, WorkItemCloseOutcome, WorkRef
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction


@domain_model
@dataclass(frozen=True)
class DeliveryWrite:
    """What a delivery landing did: whether it wrote — ``False`` for a replay — and the ids of the
    ``work-item-close-skipped`` event rows it wrote."""

    wrote: bool
    close_skipped: tuple[int, ...] = ()


class IReadChunkDeliveryRepository(Protocol):
    """Read-only chunk-delivery access."""

    def close_intents(self, chunk_id: str, *, after: int, limit: int) -> list[CloseIntent]: ...

    def close_closures(self, chunk_id: str, *, after: int, limit: int) -> list[CloseClosure]: ...

    def close_attempts(self, chunk_id: str, intent_id: int, *, after: int, limit: int) -> list[CloseAttempt]: ...

    def landing_facts(self, chunk_id: str, *, after: int, limit: int) -> list[LandingFact]:
        """At most limit landing facts in durable sequence order, strictly after the cursor."""
        ...

    def count_landed_since(self, repo: str, since: datetime) -> int:
        """How many `delivery_repo_landed` rows `repo` has recorded strictly after
        `since`; "landed" is this table's own fact, not a commit count."""
        ...

    def count_landed_since_for(self, pairs: Iterable[tuple[str, datetime]]) -> dict[tuple[str, datetime], int]:
        """`count_landed_since` for a set of ``(repo, since)`` pairs, the same repo possibly under several `since`
        values. Every requested pair answers, 0 when nothing landed."""
        ...

    def pending_close_intents(self) -> list[PendingCloseIntent]:
        """Every ``(chunk_id, ref)`` pair carrying a pending ``close_intents`` row,
        due or not, with its own ``close_intent_attempts`` history — a ``deferred`` attempt counted
        only as its ``resume_at``, never as a backoff tick; a chunk in the ephemeral
        set is excluded even if its intent enqueued before it was grouped or deleted."""
        ...


class IWriteChunkDeliveryRepository(IReadChunkDeliveryRepository, Protocol):
    """Read-write chunk-delivery access."""

    def record_delivery_landed(
        self, chunk_id: str, *, at: datetime, close_decision: CloseEnqueueDecision
    ) -> DeliveryWrite: ...

    def finalize_delivery(
        self,
        chunk_id: str,
        *,
        from_node_id: str,
        to_node_id: str,
        choice_name: str,
        epoch: int,
        runner_id: str,
        transition_id: str,
        at: datetime,
        close_decision: CloseEnqueueDecision,
        transaction: LockedTransaction,
    ) -> DeliveryWrite:
        """Land the terminal delivery atomically and idempotently in ``transaction``, a unit that
        locks the chunk — a no-op if already landed (crash recovery). Answers ``wrote`` True iff it wrote."""
        ...

    def record_work_item_closure(
        self, chunk_id: str, *, pointer: WorkRef, outcome: WorkItemCloseOutcome, reason: str | None, at: datetime
    ) -> bool:
        """Append one closure-attempt outcome fact, idempotent per ``(chunk_id,
        pointer.source, pointer.ref, outcome)``. ``reason`` carries the failure/gone
        detail; ``None`` for ``closed``. A ``closed``/``gone``/``skipped`` outcome also retires the
        matching pending ``close_intents`` row, in the same transaction, whether or not
        this call wrote a fresh outcome row — a replay finishes an interrupted retirement;
        never a ``failed`` one's. A ``failed`` outcome instead appends a
        ``close_intent_attempts`` row for its matching intent, in the same transaction, on
        every call (replays included) — the backoff clock's own tick; a pointer with no matching pending intent (never
        enqueued) records none. Returns True iff it wrote a fresh outcome row."""
        ...

    def record_close_attempt_deferred(self, intent_id: int, *, at: datetime, resume_at: datetime) -> None:
        """Append one ``deferred`` ``close_intent_attempts`` row for ``intent_id`` — the forge's rate
        budget turned the close away until ``resume_at``. A single insert, its own transaction; it
        writes no outcome fact and spends no backoff."""
        ...
