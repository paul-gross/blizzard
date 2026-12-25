"""The chunk-movement repository seam — a chunk's graph-driven transitions,
cross-graph migrations, restarts, and requeues."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from winter_fleet.foundation.migration_source import MigrationSource
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.artifact.model import StoredArtifact
from winter_fleet.hub.domain.chunk.flow_writes import LeverWrite
from winter_fleet.hub.domain.chunk.model import CloseEnqueueDecision
from winter_fleet.hub.domain.chunk.ports.fence import Claimant, EpochAdmission, FenceRefusal
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction


@domain_model
@dataclass(frozen=True)
class TransitionWrite:
    """What a transition admitted past the fence wrote: the ids of the ``work-item-close-skipped`` event rows."""

    close_skipped: tuple[int, ...] = ()


@domain_model
@dataclass(frozen=True)
class MigrationWrite:
    """What a fresh cross-graph migration wrote: its ``migration_id``, and the ids of the
    ``work-item-close-skipped`` event rows."""

    migration_id: str
    close_skipped: tuple[int, ...] = ()


class IReadChunkMovementRepository(Protocol):
    """Read-only chunk-movement access."""

    def accepted_transition_target(self, chunk_id: str, *, from_node_id: str, epoch: int) -> str | None:
        """The ``to_node_id`` of an already-accepted transition out of ``from_node_id`` at
        ``epoch`` — the idempotency probe for a re-applied completion, or None."""
        ...

    def accepted_migration(self, chunk_id: str, *, from_node_id: str, epoch: int) -> bool:
        """True iff a cross-graph migration is already recorded for ``(chunk_id,
        from_node_id, epoch)`` — the replay probe for a re-applied cross-graph
        completion. A migration writes no transition, so :meth:`accepted_transition_target`
        never sees it; this is its counterpart."""
        ...


class IWriteChunkMovementRepository(IReadChunkMovementRepository, Protocol):
    """Read-write chunk-movement access."""

    def record_transition(
        self,
        *,
        transition_id: str,
        chunk_id: str,
        from_node_id: str | None,
        to_node_id: str,
        choice_name: str | None,
        epoch: int,
        admission: EpochAdmission,
        terminal: bool,
        claimant: Claimant | None = None,
        runner_id: str,
        at: datetime,
        artifacts: list[StoredArtifact],
        close_decision: CloseEnqueueDecision,
        decision_id: str | None = None,
        reason: str | None = None,
        starts_next: bool,
        transaction: LockedTransaction,
    ) -> TransitionWrite | FenceRefusal:
        """One node-step's transition and its artifacts, written in ``transaction``, a unit that locks
        ``chunk_id`` (``bzh:transaction-participation``), atomically
        behind the write fence (``bzh:epoch-fencing``) — a refusal writes nothing and is
        returned. ``decision_id`` is set only on a gate-resolving transition. It ends the visit's ``step_starts`` row;
        ``starts_next`` starts ``to_node_id``'s while the route is live."""
        ...

    def record_migration(
        self,
        chunk_id: str,
        *,
        from_node_id: str | None,
        from_graph_id: str,
        to_graph_id: str,
        landed_node_id: str | None,
        choice_name: str | None,
        decision_id: str | None = None,
        model: str | None,
        epoch: int,
        admission: EpochAdmission,
        terminal: bool,
        claimant: Claimant | None = None,
        at: datetime,
        artifacts: list[StoredArtifact],
        close_decision: CloseEnqueueDecision,
        source: MigrationSource,
        release_route: bool = True,
        clear_intent: bool = False,
        migration_id: str | None = None,
        transaction: LockedTransaction,
    ) -> MigrationWrite | FenceRefusal | None:
        """Record a cross-graph migration in ``transaction``, a unit that locks ``chunk_id``
        (``bzh:transaction-participation``), atomically and idempotently per ``(chunk_id, from_node_id, epoch)``,
        behind the write fence (``bzh:epoch-fencing``): the ``chunk_migrations`` fact, the ``chunks.graph_id``
        re-pin, the route release (unless ``release_route`` is ``False``), the step's ``artifacts``, and — when
        ``clear_intent`` — the intent clear. Returns the :class:`MigrationWrite`, ``None`` on replay, or the
        :class:`FenceRefusal` that wrote nothing."""
        ...

    def record_restart(
        self,
        chunk_id: str,
        *,
        from_node_id: str | None,
        to_node_id: str,
        by: str,
        at: datetime,
        decision_id: str | None = None,
        answered_question_ids: Sequence[str] = (),
        answer: str = "",
        to_graph_id: str | None = None,
        note: str | None = None,
        waiting: Sequence[str],
        starts_next: bool,
        transaction: LockedTransaction,
    ) -> LeverWrite:
        """Record a ``chunk.restarted`` fact — the chunk forced onto ``to_node_id`` at an epoch above its newest — in
        ``transaction``, locking ``chunk_id`` (``bzh:transaction-participation``), in one write with its answers, the
        ``decision_id``, and with ``to_graph_id`` the re-pinning migration and its cleared intent. Each ``waiting``
        submission closes ``restarted`` first, in order. It ends the visit's ``step_starts`` row; ``starts_next`` starts
        the landed one while the route is live. Returns the ``chunk_restarts.id`` and the ``withdrawn`` facts."""
        ...

    def record_requeue(
        self,
        chunk_id: str,
        *,
        at: datetime,
        by: str | None = None,
        note: str | None = None,
        transaction: LockedTransaction,
    ) -> int:
        """Record a ``requeue.recorded`` fact — supersedes an open escalation — in ``transaction``, a unit that
        locks ``chunk_id`` (``bzh:transaction-participation``), atomically
        with the route release it always accompanies.

        Returns the freshly-written ``requeues.id``."""
        ...
