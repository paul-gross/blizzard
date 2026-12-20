"""SQLAlchemy adapter for the chunk escalations seam (package-private).

All ``sqlalchemy`` usage is confined here (``bzh:dependency-inversion``). Facts only
(``bzh:facts-not-status``): every write appends a row; nothing here derives status.
Timestamps arrive already stamped (``bzh:injected-clock``)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, Row

from winter_fleet.foundation.clock import IClock
from winter_fleet.hub.domain.artifact.model import StoredArtifact
from winter_fleet.hub.domain.chunk.model import CloseEnqueueDecision
from winter_fleet.hub.domain.chunk.ports.escalations import (
    BounceEscalationOutcome,
    EscalationWrite,
    IWriteChunkEscalationsRepository,
)
from winter_fleet.hub.domain.chunk.ports.fence import Claimant, EpochAdmission, FenceRefusal
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction
from winter_fleet.hub.domain.projects.model import ProjectId
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal.chunk_rows import (
    enqueue_close_intents,
    ephemeral_ids_select,
    fence,
    insert_artifacts,
    is_landing_marker,
    record_hub_lease,
)
from winter_fleet.hub.store.internal.chunk_terminal_predicates import maybe_live
from winter_fleet.hub.store.internal.newest_fact import newer_row_exists
from winter_fleet.hub.store.scoped import ScopedConnections
from winter_fleet.hub.store.transactions import connection_for


class ChunkEscalationsStore:
    """The chunk's escalation and delivery-bounce facts."""

    def __init__(self, store: ScopedConnections, clock: IClock) -> None:
        self._store = store
        self._clock = clock

    def escalation_candidates(self, *, project: ProjectId | None = None, chunk_id: str | None = None) -> list[str]:
        return list(self.newest_escalation_per_chunk(project, chunk_id))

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
        conn = connection_for(self._store, transaction, chunk=chunk_id)
        refusal = fence(conn, chunk_id, epoch=epoch, admission=admission, terminal=terminal, claimant=claimant)
        if refusal is not None:
            return refusal
        result = conn.execute(
            self._store.insert(s.escalations).values(
                chunk_id=chunk_id,
                epoch=epoch,
                takeover_command=takeover_command,
                wrapped_takeover_command=wrapped_takeover_command,
                decision_id=decision_id,
                cause=cause,
                detail=detail,
                source_node_id=source_node_id,
                choice=choice,
                recorded_at=at,
            )
        )
        key = result.inserted_primary_key
        insert_artifacts(conn, chunk_id, artifacts, at=at)
        escalation_id = int(key[0]) if key is not None else 0
        if close_decision is not None and any(is_landing_marker(row.name, row.data) for row in artifacts):
            return EscalationWrite(
                escalation_id, enqueue_close_intents(conn, chunk_id, at=at, close_decision=close_decision)
            )
        return EscalationWrite(escalation_id)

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
        return self._bounce_conn(
            connection_for(self._store, transaction, chunk=chunk_id),
            chunk_id,
            epoch=epoch,
            admission=admission,
            terminal=terminal,
            cause=cause,
            envelope=envelope,
            at=at,
            visit_node_id=visit_node_id,
        )

    def _bounce_conn(
        self,
        conn: Connection,
        chunk_id: str,
        *,
        epoch: int,
        admission: EpochAdmission,
        terminal: bool,
        cause: str,
        envelope: str,
        at: datetime,
        visit_node_id: str | None = None,
    ) -> bool:
        """The bounce's replay guard and insert, behind the fence. With ``visit_node_id`` the guard matches the exit
        it replays: a bounce at the epoch counts as this one's replay only once that node's own ``bounce-envelope``
        rides at the epoch — a follow-latest hop leaves the landed node's visit at the epoch the hop's bounce
        recorded, and its own later bounce is a different exit."""
        already = conn.execute(
            self._store.select(s.chunk_bounces, s.chunk_bounces.c.id).where(
                (s.chunk_bounces.c.chunk_id == chunk_id) & (s.chunk_bounces.c.epoch == epoch)
            )
        ).first()
        if already is not None and visit_node_id is not None:
            already = conn.execute(
                self._store.select(s.artifacts, s.artifacts.c.artifact_id).where(
                    (s.artifacts.c.chunk_id == chunk_id)
                    & (s.artifacts.c.epoch == epoch)
                    & (s.artifacts.c.node_id == visit_node_id)
                    & (s.artifacts.c.name == "bounce-envelope")
                )
            ).first()
        if already is not None:
            return False
        if fence(conn, chunk_id, epoch=epoch, admission=admission, terminal=terminal) is not None:
            return False
        conn.execute(
            self._store.insert(s.chunk_bounces).values(
                chunk_id=chunk_id, epoch=epoch, cause=cause, envelope=envelope, recorded_at=at
            )
        )
        return True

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
        return self._bounce_escalation_conn(
            connection_for(self._store, transaction, chunk=chunk_id),
            chunk_id,
            epoch=epoch,
            admission=admission,
            terminal=terminal,
            runner_id=runner_id,
            takeover_command=takeover_command,
            at=at,
            cause=cause,
            detail=detail,
        )

    def _bounce_escalation_conn(
        self,
        conn: Connection,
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
    ) -> BounceEscalationOutcome:
        """``conn`` already holds ``chunk_id``'s row lock."""
        already = conn.execute(
            self._store.select(s.escalations, s.escalations.c.id).where(
                (s.escalations.c.chunk_id == chunk_id) & (s.escalations.c.epoch == epoch)
            )
        ).first()
        if already is not None:
            return BounceEscalationOutcome.ALREADY_RECORDED
        if fence(conn, chunk_id, epoch=epoch, admission=admission, terminal=terminal) is not None:
            return BounceEscalationOutcome.REFUSED
        record_hub_lease(conn, chunk_id, epoch=epoch, runner_id=runner_id, at=at)
        conn.execute(
            self._store.insert(s.escalations).values(
                chunk_id=chunk_id,
                epoch=epoch,
                takeover_command=takeover_command,
                cause=cause,
                detail=detail,
                recorded_at=at,
            )
        )
        return BounceEscalationOutcome.RECORDED

    def newest_escalation_per_chunk(
        self, project: ProjectId | None = None, chunk_id: str | None = None
    ) -> dict[str, Row[Any]]:
        """The newest ``escalations`` row per chunk, over the chunks whose newest escalation *might*
        still be open — a chunk a terminal fact settles, or one grouped away or deleted, can never
        hold an open escalation, and neither can one a later lease or requeue supersedes, so each is
        excluded in the query rather than loaded and dropped by the fold.

        A **drop-only** narrowing: each excluding arm must be one that
        ``src/winter_fleet/hub/domain/chunk/model.py``'s ``ChunkFacts.open_escalation`` also closes on."""
        live_chunk_ids = self._store.select(s.chunks, s.chunks.c.chunk_id).where(
            maybe_live(self._store), s.chunks.c.chunk_id.not_in(ephemeral_ids_select(self._store))
        )
        if project is not None:
            live_chunk_ids = live_chunk_ids.where(s.chunks.c.project_id == project)
        if chunk_id is not None:
            live_chunk_ids = live_chunk_ids.where(s.chunks.c.chunk_id == chunk_id)
        with self._store.read("newest_escalation_per_chunk") as conn:
            newer = s.escalations.alias("newer")
            beaten = newer_row_exists(
                self._store,
                newer,
                partition=[(s.escalations.c.chunk_id, newer.c.chunk_id)],
                order=[(s.escalations.c.recorded_at, newer.c.recorded_at), (s.escalations.c.id, newer.c.id)],
            )
            leased_since = self._store.exists(
                s.lease_facts,
                s.lease_facts.c.chunk_id == s.escalations.c.chunk_id,
                s.lease_facts.c.minted_at > s.escalations.c.recorded_at,
            )
            requeued_since = self._store.exists(
                s.requeues,
                s.requeues.c.chunk_id == s.escalations.c.chunk_id,
                s.requeues.c.requeued_at > s.escalations.c.recorded_at,
            )
            rows = conn.execute(
                self._store.select(s.escalations).where(
                    s.escalations.c.chunk_id.in_(live_chunk_ids), ~beaten, ~leased_since, ~requeued_since
                )
            ).all()
            return {e.chunk_id: e for e in rows}


_escalations_conforms: type[IWriteChunkEscalationsRepository] = ChunkEscalationsStore
