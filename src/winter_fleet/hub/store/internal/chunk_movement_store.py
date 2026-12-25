"""SQLAlchemy adapter for the chunk movement seam (package-private).

All ``sqlalchemy`` usage is confined here (``bzh:dependency-inversion``). Facts only
(``bzh:facts-not-status``): every write appends a row that happened and status is
derived. Timestamps arrive already stamped (``bzh:injected-clock``).

``record_transition`` and ``record_migration`` are each one
transaction on one connection — the shared row helpers below are plain function calls
inside that same ``with self._store.write(...)`` block, never a second connection — and
each locks the chunk row, then fences (``bzh:epoch-fencing``), before its first insert."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import Connection

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.ids import Id, IdPrefix
from winter_fleet.foundation.migration_source import MigrationSource
from winter_fleet.foundation.store.batching import id_batches
from winter_fleet.hub.domain.artifact.model import StoredArtifact
from winter_fleet.hub.domain.chunk.flow_writes import LeverWrite
from winter_fleet.hub.domain.chunk.model import CloseEnqueueDecision, RouteReleaseCause
from winter_fleet.hub.domain.chunk.ports.fence import Claimant, EpochAdmission, EpochOwner, FenceRefusal
from winter_fleet.hub.domain.chunk.ports.movement import IWriteChunkMovementRepository, MigrationWrite, TransitionWrite
from winter_fleet.hub.domain.graph.model import RESERVED_TERMINAL
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal.chunk_rows import (
    DEFAULT_MODEL,
    enqueue_close_intents,
    fence,
    graph_id_of,
    insert_artifacts,
    is_landing_marker,
    latest_epoch,
    next_route_seq,
    record_epoch_owner,
    route_of_conn,
)
from winter_fleet.hub.store.internal.flow_rows import withdraw_waiting
from winter_fleet.hub.store.internal.step_start_rows import end_visit, start_visit
from winter_fleet.hub.store.scoped import ScopedConnections, statements_of
from winter_fleet.hub.store.transactions import connection_for


class ChunkMovementStore:
    """The chunk's graph movement — transitions, migrations, restarts, requeues."""

    def __init__(self, store: ScopedConnections, clock: IClock) -> None:
        self._store = store
        self._clock = clock

    def accepted_transition_target(self, chunk_id: str, *, from_node_id: str, epoch: int) -> str | None:
        with self._store.read("accepted_transition_target") as conn:
            row = conn.execute(
                self._store.select(s.transitions, s.transitions.c.to_node_id).where(
                    (s.transitions.c.chunk_id == chunk_id)
                    & (s.transitions.c.from_node_id == from_node_id)
                    & (s.transitions.c.epoch == epoch)
                )
            ).first()
            return row.to_node_id if row is not None else None

    def accepted_migration(self, chunk_id: str, *, from_node_id: str, epoch: int) -> bool:
        """See ``src/winter_fleet/hub/domain/chunk/ports/movement.py``'s
        ``IReadChunkMovementRepository.accepted_migration``."""
        with self._store.read("accepted_migration") as conn:
            return self._migration_exists(conn, chunk_id, from_node_id=from_node_id, epoch=epoch)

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
        starts_next: bool = False,
        transaction: LockedTransaction,
    ) -> TransitionWrite | FenceRefusal:
        return self._record_transition_conn(
            connection_for(self._store, transaction, chunk=chunk_id),
            transition_id=transition_id,
            chunk_id=chunk_id,
            from_node_id=from_node_id,
            to_node_id=to_node_id,
            choice_name=choice_name,
            epoch=epoch,
            admission=admission,
            terminal=terminal,
            claimant=claimant,
            runner_id=runner_id,
            at=at,
            artifacts=artifacts,
            close_decision=close_decision,
            decision_id=decision_id,
            reason=reason,
            starts_next=starts_next,
        )

    def _record_transition_conn(
        self,
        conn: Connection,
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
        starts_next: bool = False,
    ) -> TransitionWrite | FenceRefusal:
        refusal = fence(conn, chunk_id, epoch=epoch, admission=admission, terminal=terminal, claimant=claimant)
        if refusal is not None:
            return refusal
        conn.execute(
            self._store.insert(s.transitions).values(
                transition_id=transition_id,
                chunk_id=chunk_id,
                graph_id=graph_id_of(conn, chunk_id),
                from_node_id=from_node_id,
                to_node_id=to_node_id,
                choice_name=choice_name,
                decision_id=decision_id,
                reason=reason,
                epoch=epoch,
                runner_id=runner_id,
                recorded_at=at,
            )
        )
        end_visit(conn, chunk_id, at=at)
        if starts_next and route_of_conn(conn, chunk_id) is not None:
            start_visit(
                conn, chunk_id, node_id=to_node_id, entered_by=f"transition:{transition_id}", at=at, clock=self._clock
            )
        insert_artifacts(conn, chunk_id, artifacts, at=at)
        if to_node_id == RESERVED_TERMINAL or any(is_landing_marker(row.name, row.data) for row in artifacts):
            return TransitionWrite(enqueue_close_intents(conn, chunk_id, at=at, close_decision=close_decision))
        return TransitionWrite()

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
        """See ``src/winter_fleet/hub/domain/chunk/ports/movement.py``'s
        ``IWriteChunkMovementRepository.record_migration``."""
        return self._record_migration_conn(
            connection_for(self._store, transaction, chunk=chunk_id),
            chunk_id,
            from_node_id=from_node_id,
            from_graph_id=from_graph_id,
            to_graph_id=to_graph_id,
            landed_node_id=landed_node_id,
            choice_name=choice_name,
            decision_id=decision_id,
            model=model,
            epoch=epoch,
            admission=admission,
            terminal=terminal,
            claimant=claimant,
            at=at,
            artifacts=artifacts,
            close_decision=close_decision,
            source=source,
            release_route=release_route,
            clear_intent=clear_intent,
            migration_id=migration_id,
        )

    def _record_migration_conn(
        self,
        conn: Connection,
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
    ) -> MigrationWrite | FenceRefusal | None:
        if self._migration_exists(conn, chunk_id, from_node_id=from_node_id, epoch=epoch):
            return None
        refusal = fence(conn, chunk_id, epoch=epoch, admission=admission, terminal=terminal, claimant=claimant)
        if refusal is not None:
            return refusal
        resolved_migration_id = (
            migration_id if migration_id is not None else Id.mint(IdPrefix.MIGRATION, self._clock).value
        )
        conn.execute(
            self._store.insert(s.chunk_migrations).values(
                migration_id=resolved_migration_id,
                chunk_id=chunk_id,
                from_node_id=from_node_id,
                from_graph_id=from_graph_id,
                to_graph_id=to_graph_id,
                landed_node_id=landed_node_id,
                choice_name=choice_name,
                decision_id=decision_id,
                model_after=model,
                epoch=epoch,
                recorded_at=at,
                source=source.value,
            )
        )
        values: dict[str, str | None] = {"graph_id": to_graph_id}
        if model is not None:
            # Written INLINE: a second transactional write would split the
            # durable fact from the pin it implies (`hub:migration-pin-consistent`).
            values["default_model"] = DEFAULT_MODEL.encode([model])
        if clear_intent:
            values["intended_migration"] = None
        conn.execute(self._store.update(s.chunks).where(s.chunks.c.chunk_id == chunk_id).values(**values))
        end_visit(conn, chunk_id, at=at)
        if release_route:
            conn.execute(
                self._store.insert(s.route_released).values(
                    chunk_id=chunk_id,
                    released_at=at,
                    seq=next_route_seq(conn, chunk_id),
                    cause=RouteReleaseCause.MIGRATION.value,
                )
            )
        insert_artifacts(conn, chunk_id, artifacts, at=at)
        if any(is_landing_marker(row.name, row.data) for row in artifacts):
            return MigrationWrite(
                resolved_migration_id, enqueue_close_intents(conn, chunk_id, at=at, close_decision=close_decision)
            )
        return MigrationWrite(resolved_migration_id)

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
        starts_next: bool = False,
        transaction: LockedTransaction,
    ) -> LeverWrite:
        conn = connection_for(self._store, transaction, chunk=chunk_id)
        withdrawn = withdraw_waiting(conn, waiting, outcome="restarted", at=at)
        epoch = latest_epoch(conn, chunk_id) + 1
        for batch in id_batches(list(dict.fromkeys(answered_question_ids))):
            already = set(
                conn.execute(
                    self._store.select(s.question_answers, s.question_answers.c.question_id).where(
                        s.question_answers.c.question_id.in_(batch)
                    )
                ).scalars()
            )
            missing = [
                {"question_id": question_id, "answer": answer, "answered_by": by, "answered_at": at}
                for question_id in batch
                if question_id not in already
            ]
            if missing:
                conn.execute(self._store.insert(s.question_answers), missing)
        from_graph_id = graph_id_of(conn, chunk_id)
        if to_graph_id is not None:
            self._repin_by_restart(
                conn,
                chunk_id,
                from_node_id=from_node_id,
                from_graph_id=from_graph_id,
                to_graph_id=to_graph_id,
                landed_node_id=to_node_id,
                epoch=epoch,
                at=at,
            )
        result = conn.execute(
            self._store.insert(s.chunk_restarts).values(
                chunk_id=chunk_id,
                graph_id=to_graph_id if to_graph_id is not None else from_graph_id,
                from_node_id=from_node_id,
                from_graph_id=from_graph_id if to_graph_id is not None else None,
                to_node_id=to_node_id,
                epoch=epoch,
                decision_id=decision_id,
                restarted_by=by,
                recorded_at=at,
                note=note,
            )
        )
        record_epoch_owner(conn, chunk_id, epoch, EpochOwner.hub(), at=at)
        end_visit(conn, chunk_id, at=at)
        key = result.inserted_primary_key
        restart_id = int(key[0]) if key is not None else 0
        if starts_next and route_of_conn(conn, chunk_id) is not None:
            start_visit(
                conn, chunk_id, node_id=to_node_id, entered_by=f"restart:{restart_id}", at=at, clock=self._clock
            )
        return LeverWrite(restart_id, withdrawn)

    def record_requeue(
        self,
        chunk_id: str,
        *,
        at: datetime,
        by: str | None = None,
        note: str | None = None,
        transaction: LockedTransaction,
    ) -> int:
        conn = connection_for(self._store, transaction, chunk=chunk_id)
        result = conn.execute(
            self._store.insert(s.requeues).values(chunk_id=chunk_id, requeued_at=at, requeued_by=by, note=note)
        )
        key = result.inserted_primary_key
        return int(key[0]) if key is not None else 0

    def _repin_by_restart(
        self,
        conn: Connection,
        chunk_id: str,
        *,
        from_node_id: str | None,
        from_graph_id: str,
        to_graph_id: str,
        landed_node_id: str,
        epoch: int,
        at: datetime,
    ) -> None:
        """A cross-graph restart's migration half, inside the restart's own transaction: the
        fact that owns the re-pin, the pin, and the standing intent this eager move supersedes.
        Stamped at the restart's own ``(recorded_at, epoch)`` — the tie
        ``src/winter_fleet/hub/domain/chunk/model.py``'s ``ChunkFacts.latest_movement`` breaks. No route
        release and no ``decision_id``, which is the restart fact's alone."""
        conn.execute(
            self._store.insert(s.chunk_migrations).values(
                migration_id=Id.mint(IdPrefix.MIGRATION, self._clock).value,
                chunk_id=chunk_id,
                from_node_id=from_node_id,
                from_graph_id=from_graph_id,
                to_graph_id=to_graph_id,
                landed_node_id=landed_node_id,
                choice_name=None,
                decision_id=None,
                model_after=None,
                epoch=epoch,
                recorded_at=at,
                source=MigrationSource.RESTART.value,
            )
        )
        conn.execute(
            self._store.update(s.chunks)
            .where(s.chunks.c.chunk_id == chunk_id)
            .values(graph_id=to_graph_id, intended_migration=None)
        )

    @staticmethod
    def _migration_exists(conn: Connection, chunk_id: str, *, from_node_id: str | None, epoch: int) -> bool:
        return (
            conn.execute(
                statements_of(conn)
                .select(s.chunk_migrations, s.chunk_migrations.c.migration_id)
                .where(
                    (s.chunk_migrations.c.chunk_id == chunk_id)
                    & (s.chunk_migrations.c.from_node_id == from_node_id)
                    & (s.chunk_migrations.c.epoch == epoch)
                )
            ).first()
            is not None
        )


_movement_conforms: type[IWriteChunkMovementRepository] = ChunkMovementStore
