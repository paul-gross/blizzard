"""The operator requeue — ``winter runner requeue <chunk-id>``.

The explicit hand-back after a human worked a needs_human chunk interactively. Appends the clearing fact, and with it
the person's note bound for the hub, in one unit (``bzh:crash-exemptions-runner``); the route is never released and the
retry budget is **carried, not reset**: a requeue buys exactly one more try. :meth:`RequeueScope.standing` says when
it is legal."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.fact_kinds import REQUEUE_NOTED
from winter_fleet.foundation.roles import domain_model
from winter_fleet.runner.hub.outbound_buffer import IWriteOutboundEnqueue, requeue_noted_payload
from winter_fleet.runner.leases.chunk_hold import ChunkHoldFacts, IReadChunkHolds
from winter_fleet.runner.leases.operator_requests import IWriteRequeueRepository
from winter_fleet.runner.transactions import IRunnerTransactions, runner_lock

if TYPE_CHECKING:
    from winter_fleet.runner.leases.escalations import ParkedEscalation

__all__ = [
    "REQUEUE_REFUSALS",
    "ChunkNotRequeueable",
    "RequeueBlockedByOpenTakeover",
    "RequeueError",
    "RequeueMark",
    "RequeueScope",
    "RequeueService",
    "RequeueStanding",
    "requeue_mark",
]


class RequeueError(Exception):
    """Base for the requeue domain's refusals."""


class RequeueBlockedByOpenTakeover(RequeueError):
    """The chunk's takeover is still open — the human's interactive session holds it."""


class ChunkNotRequeueable(RequeueError):
    """The chunk carries no escalation this runner can clear now — nothing needs_human, needs_human with no
    environment held here to spawn the fresh attempt into, a binding recovery or release pending, or an escalation
    other than the one the operator saw."""


class RequeueStanding(StrEnum):
    """Where a chunk stands for the requeue verb, in the precedence :meth:`RequeueScope.standing` applies."""

    TAKEN_OVER = "taken-over"
    NOT_NEEDS_HUMAN = "not-needs-human"
    UNHELD = "unheld"
    #: A requeue is already pending, so a second one changes nothing.
    PENDING = "pending"
    RECOVERING = "recovering"
    ESCALATION_CHANGED = "escalation-changed"
    REQUEUEABLE = "requeueable"


#: The refusal each standing raises for a requeue; ``None`` where the request is accepted.
REQUEUE_REFUSALS: Mapping[RequeueStanding, type[RequeueError] | None] = MappingProxyType(
    {
        RequeueStanding.TAKEN_OVER: RequeueBlockedByOpenTakeover,
        RequeueStanding.NOT_NEEDS_HUMAN: ChunkNotRequeueable,
        RequeueStanding.UNHELD: ChunkNotRequeueable,
        RequeueStanding.PENDING: None,
        RequeueStanding.RECOVERING: ChunkNotRequeueable,
        RequeueStanding.ESCALATION_CHANGED: ChunkNotRequeueable,
        RequeueStanding.REQUEUEABLE: None,
    }
)

_REFUSAL_TEXT: Mapping[RequeueStanding, str] = MappingProxyType(
    {
        RequeueStanding.TAKEN_OVER: (
            "chunk {chunk_id} has an open takeover — end the interactive session before requeuing"
        ),
        RequeueStanding.NOT_NEEDS_HUMAN: "chunk {chunk_id} is not needs_human — nothing to requeue",
        RequeueStanding.UNHELD: "chunk {chunk_id} holds no environment on this runner — requeue it at the hub",
        RequeueStanding.RECOVERING: (
            "chunk {chunk_id} is recovering or releasing its binding — requeue it again once that finishes"
        ),
        RequeueStanding.ESCALATION_CHANGED: "chunk {chunk_id}'s escalation changed",
    }
)


@domain_model
@dataclass(frozen=True)
class RequeueScope:
    """What the operator's request names (``bzh:domain-takes-objects``): the chunk, and the open escalation observed
    for it at the edge. Every other fact is read under the lock as
    :class:`~winter_fleet.runner.leases.chunk_hold.ChunkHoldFacts`."""

    chunk_id: str
    open_escalation: ParkedEscalation | None

    def standing(self, facts: ChunkHoldFacts) -> RequeueStanding:
        """An **open takeover** first, since a live interactive session must end before anything else touches the
        chunk; then the chunk must carry an **open escalation** — the needs_human shape this verb exists to clear;
        then it must still hold an environment here, or no fresh attempt could ever spawn. A requeue already
        **pending** changes nothing, even while a recovery or release is pending; otherwise either one refuses, and
        so does an escalation that is no longer open."""
        if facts.takeover_open:
            return RequeueStanding.TAKEN_OVER
        if self.open_escalation is None:
            return RequeueStanding.NOT_NEEDS_HUMAN
        if not facts.binding_held:
            return RequeueStanding.UNHELD
        if facts.requeue_pending:
            return RequeueStanding.PENDING
        if facts.recovery_pending:
            return RequeueStanding.RECOVERING
        if self.open_escalation.lease_id not in facts.escalation_lease_ids:
            return RequeueStanding.ESCALATION_CHANGED
        return RequeueStanding.REQUEUEABLE


@domain_model
@dataclass(frozen=True)
class RequeueMark:
    """The clearing fact a legal requeue writes, and the person's note it carries to the hub — ``None`` when none
    was left, or it was blank."""

    chunk_id: str
    at: datetime
    note: str | None = None


def requeue_mark(
    scope: RequeueScope, facts: ChunkHoldFacts, *, at: datetime, note: str | None = None
) -> RequeueMark | None:
    """The mark that clears ``scope``'s local needs_human hold at ``at``, carrying ``note`` unless it is blank; ``None``
    where a requeue is already pending, so its note is dropped; or the :class:`RequeueError` its
    :meth:`~RequeueScope.standing` raises."""
    standing = scope.standing(facts)
    refusal = REQUEUE_REFUSALS[standing]
    if refusal is not None:
        raise refusal(_REFUSAL_TEXT[standing].format(chunk_id=scope.chunk_id))
    if standing is RequeueStanding.PENDING:
        return None
    return RequeueMark(chunk_id=scope.chunk_id, at=at, note=note if note is not None and note.strip() else None)


class RequeueService:
    """Composition-root-wired: the requeue store, the outbound buffer's append, the chunk-hold reads, the runner's units
    and the key they lock, and the clock."""

    def __init__(
        self,
        store: IWriteRequeueRepository,
        outbound: IWriteOutboundEnqueue,
        holds: IReadChunkHolds,
        transactions: IRunnerTransactions,
        runner_id: str,
        clock: IClock,
    ) -> None:
        self._store = store
        self._outbound = outbound
        self._holds = holds
        self._transactions = transactions
        self._runner_id = runner_id
        self._clock = clock

    def requeue(self, scope: RequeueScope, *, note: str | None = None) -> None:
        """Clear ``scope.chunk_id``'s local needs_human hold, or raise the ``409``-mapped
        refusal :func:`requeue_mark` names. ``scope`` is already resolved by the caller
        (``bzh:domain-takes-objects``). The mark's note is buffered for the hub in the unit that writes the mark."""
        with self._transactions.begin() as unit:
            locked = unit.lock_set(keys=[runner_lock(self._runner_id)])
            facts = self._holds.hold_facts(scope.chunk_id, transaction=locked)
            mark = requeue_mark(scope, facts, at=self._clock.now(), note=note)
            if mark is not None:
                self._store.record_requeue(chunk_id=mark.chunk_id, at=mark.at, transaction=locked)
                if mark.note is not None:
                    self._outbound.enqueue_outbound(
                        kind=REQUEUE_NOTED,
                        chunk_id=mark.chunk_id,
                        lease_id=None,
                        payload=json.dumps(requeue_noted_payload(mark.chunk_id, mark.note, at=mark.at)),
                        created_at=mark.at,
                        transaction=locked,
                    )
