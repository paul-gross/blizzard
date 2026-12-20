"""The chunk-escalations repository seam — a chunk parked on
``needs_human``, including one raised by a bounce-cap crossing."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.artifact.model import StoredArtifact
from winter_fleet.hub.domain.chunk.model import ChunkFacts, CloseEnqueueDecision, EscalationFact, EscalationOpen
from winter_fleet.hub.domain.chunk.ports.fence import Claimant, EpochAdmission, FenceRefusal
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction
from winter_fleet.hub.domain.projects.model import ProjectId


class BounceEscalationOutcome(StrEnum):
    """The result of one bounce-cap escalation attempt.

    ``ALREADY_RECORDED`` means an earlier attempt escalated at this epoch, so the chunk is
    escalated all the same; only ``REFUSED`` (the fence turned it away) leaves it unescalated."""

    RECORDED = "recorded"
    ALREADY_RECORDED = "already_recorded"
    REFUSED = "refused"


@domain_model
@dataclass(frozen=True)
class EscalationWrite:
    """What an escalation admitted past the fence wrote: its row id, and the ids of the ``work-item-close-skipped``
    event rows its landing-marker artifacts owed."""

    escalation_id: int
    close_skipped: tuple[int, ...] = ()


def _stored_id(escalation: EscalationFact) -> int:
    """The row id of an escalation read from the store — ``None`` only on a fact built without one."""
    if escalation.id is None:
        raise ValueError("an open escalation read from the store carries its row id")
    return escalation.id


def open_escalations(candidates: Iterable[str], facts: Mapping[str, ChunkFacts]) -> list[EscalationOpen]:
    """The open escalation of each of ``candidates`` that holds one, in ``candidates``' order, each decided by
    :meth:`ChunkFacts.open_escalation` — the rule's one implementation, never a second derivation from raw rows. A
    candidate absent from ``facts`` (ephemeral or unknown) holds none."""
    return [
        EscalationOpen(
            escalation_id=_stored_id(open_),
            chunk_id=chunk_id,
            recorded_at=open_.recorded_at,
            takeover_command=open_.takeover_command,
            cause=open_.cause,
            detail=open_.detail,
        )
        for chunk_id in candidates
        if (chunk_facts := facts.get(chunk_id)) is not None and (open_ := chunk_facts.open_escalation()) is not None
    ]


class IReadChunkEscalationsRepository(Protocol):
    """Read-only chunk-escalations access. Holds no openness decision: :func:`open_escalations` makes it."""

    def escalation_candidates(self, *, project: ProjectId | None = None, chunk_id: str | None = None) -> list[str]:
        """The chunks, of ``project`` and/or ``chunk_id`` when given, whose newest escalation might still be open — a
        sound, drop-only prefilter of what :func:`open_escalations` decides."""
        ...


class IWriteChunkEscalationsRepository(IReadChunkEscalationsRepository, Protocol):
    """Read-write chunk-escalations access."""

    def record_escalation(
        self,
        chunk_id: str,
        *,
        epoch: int,
        admission: EpochAdmission,
        terminal: bool,
        claimant: Claimant | None = None,
        takeover_command: str,
        at: datetime,
        decision_id: str | None = None,
        wrapped_takeover_command: str = "",
        cause: str | None,
        detail: str | None,
        source_node_id: str | None = None,
        choice: str | None = None,
        artifacts: Sequence[StoredArtifact] = (),
        close_decision: CloseEnqueueDecision | None = None,
        transaction: LockedTransaction,
    ) -> EscalationWrite | FenceRefusal:
        """Record an ``escalation.recorded`` fact (the chunk derives ``needs_human``) behind the write fence
        (``bzh:epoch-fencing``); a refusal writes nothing and is returned. ``decision_id``, when set, closes a gate
        decision no transition or migration will. ``artifacts`` commit or roll back with the escalation row; a
        landing-marker among them owes close intents by ``close_decision``. Joins ``transaction``, a unit that
        locks ``chunk_id`` (``bzh:transaction-participation``)."""
        ...

    def record_bounce(
        self,
        chunk_id: str,
        *,
        epoch: int,
        admission: EpochAdmission,
        terminal: bool,
        cause: str,
        envelope: str,
        at: datetime,
        visit_node_id: str | None = None,
        transaction: LockedTransaction,
    ) -> bool:
        """Record one delivery kick-back in ``transaction``, a unit that locks ``chunk_id``
        (``bzh:transaction-participation``), idempotent by ``(chunk_id, epoch)`` — narrowed, given
        ``visit_node_id``, to that node's own exit — and behind the write fence (``bzh:epoch-fencing``): a replay, a
        terminal chunk, or a stale ``epoch`` writes nothing. Append-only, and the sole input
        :meth:`ChunkFacts.bounce_count` derives from. Returns True iff it wrote."""
        ...

    def record_bounce_escalation(
        self,
        chunk_id: str,
        *,
        epoch: int,
        admission: EpochAdmission,
        terminal: bool,
        runner_id: str,
        takeover_command: str,
        at: datetime,
        cause: str,
        detail: str,
        transaction: LockedTransaction,
    ) -> BounceEscalationOutcome:
        """Escalate a chunk at a hub node in ``transaction``, a unit that locks ``chunk_id``
        (``bzh:transaction-participation``) — committed with the turn's end — idempotent by the escalation's
        existence at ``epoch``. The hub lease and the escalation fact land together;
        no transition is recorded. Handed the visit's epoch plus one
        with :attr:`EpochAdmission.ABOVE`, so the escalation opens the next visit; behind the write fence
        (``bzh:epoch-fencing``), a terminal chunk or a stale ``epoch`` writes nothing and is ``REFUSED``."""
        ...
