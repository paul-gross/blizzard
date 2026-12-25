"""SQLAlchemy adapter for the chunk hub-exec seam (package-private).

All ``sqlalchemy`` usage is confined here (``bzh:dependency-inversion``). Facts only
(``bzh:facts-not-status``): every write appends a row; nothing here derives status. Timestamps arrive already stamped
(``bzh:injected-clock``).

``record_hub_step_transition`` writes on its caller's one locked connection — the
shared row helpers below are plain function calls on that same connection, never a
second one."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Connection

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.wait_kinds import WaitKind
from winter_fleet.hub.domain.artifact.model import StoredArtifact
from winter_fleet.hub.domain.chunk.model import CloseEnqueueDecision, RouteReleaseCause
from winter_fleet.hub.domain.chunk.ports.fence import EpochAdmission
from winter_fleet.hub.domain.chunk.ports.hub_exec import HubStepTransitionWrite, IWriteChunkHubExecRepository
from winter_fleet.hub.domain.graph.model import RESERVED_TERMINAL
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal.chunk_rows import (
    enqueue_close_intents,
    fence,
    graph_id_of,
    insert_artifacts,
    is_landing_marker,
    next_route_seq,
    record_hub_lease,
    route_of_conn,
)
from winter_fleet.hub.store.internal.step_start_rows import end_visit, start_visit
from winter_fleet.hub.store.scoped import ScopedConnections
from winter_fleet.hub.store.transactions import connection_for


class ChunkHubExecStore:
    """The generic hub command node's own step-transition facts (#65)."""

    def __init__(self, store: ScopedConnections, clock: IClock) -> None:
        self._store = store
        self._clock = clock

    def record_hub_step_transition(
        self,
        chunk_id: str,
        *,
        from_node_id: str,
        to_node_id: str,
        choice_name: str,
        epoch: int,
        admission: EpochAdmission,
        terminal: bool,
        runner_id: str,
        transition_id: str,
        at: datetime,
        artifacts: list[StoredArtifact],
        release_route: bool,
        close_decision: CloseEnqueueDecision,
        starts_next: bool = False,
        transaction: LockedTransaction,
    ) -> HubStepTransitionWrite:
        return self._transition_conn(
            connection_for(self._store, transaction, chunk=chunk_id),
            chunk_id,
            from_node_id=from_node_id,
            to_node_id=to_node_id,
            choice_name=choice_name,
            epoch=epoch,
            admission=admission,
            terminal=terminal,
            runner_id=runner_id,
            transition_id=transition_id,
            at=at,
            artifacts=artifacts,
            release_route=release_route,
            close_decision=close_decision,
            starts_next=starts_next,
        )

    def _transition_conn(
        self,
        conn: Connection,
        chunk_id: str,
        *,
        from_node_id: str,
        to_node_id: str,
        choice_name: str,
        epoch: int,
        admission: EpochAdmission,
        terminal: bool,
        runner_id: str,
        transition_id: str,
        at: datetime,
        artifacts: list[StoredArtifact],
        release_route: bool,
        close_decision: CloseEnqueueDecision,
        starts_next: bool = False,
    ) -> HubStepTransitionWrite:
        """``conn`` already holds ``chunk_id``'s row lock."""
        already = conn.execute(
            self._store.select(s.transitions, s.transitions.c.transition_id).where(
                (s.transitions.c.chunk_id == chunk_id)
                & (s.transitions.c.from_node_id == from_node_id)
                & (s.transitions.c.epoch == epoch)
            )
        ).first()
        if already is not None:
            return HubStepTransitionWrite(wrote=False)
        if fence(conn, chunk_id, epoch=epoch, admission=admission, terminal=terminal) is not None:
            return HubStepTransitionWrite(wrote=False)
        record_hub_lease(conn, chunk_id, epoch=epoch, runner_id=runner_id, at=at)
        end_visit(conn, chunk_id, at=at)
        conn.execute(
            self._store.insert(s.transitions).values(
                transition_id=transition_id,
                chunk_id=chunk_id,
                graph_id=graph_id_of(conn, chunk_id),
                from_node_id=from_node_id,
                to_node_id=to_node_id,
                choice_name=choice_name,
                decision_id=None,
                epoch=epoch,
                runner_id=runner_id,
                recorded_at=at,
            )
        )
        insert_artifacts(conn, chunk_id, artifacts, at=at)
        if release_route:
            conn.execute(
                self._store.insert(s.route_released).values(
                    chunk_id=chunk_id,
                    released_at=at,
                    seq=next_route_seq(conn, chunk_id),
                    cause=RouteReleaseCause.HUB_STEP.value,
                )
            )
        if starts_next and route_of_conn(conn, chunk_id) is not None:
            start_visit(
                conn, chunk_id, node_id=to_node_id, entered_by=f"transition:{transition_id}", at=at, clock=self._clock
            )
        if to_node_id == RESERVED_TERMINAL or any(is_landing_marker(row.name, row.data) for row in artifacts):
            close_skipped = enqueue_close_intents(conn, chunk_id, at=at, close_decision=close_decision)
            return HubStepTransitionWrite(wrote=True, close_skipped=close_skipped)
        return HubStepTransitionWrite(wrote=True)

    def record_hub_node_poll(
        self,
        chunk_id: str,
        *,
        node_id: str,
        epoch: int,
        kind: WaitKind,
        at: datetime,
        transaction: LockedTransaction,
        next_poll_at: datetime | None = None,
    ) -> None:
        """Record a wait in ``transaction``, coalescing consecutive parked polls."""
        conn = connection_for(self._store, transaction, chunk=chunk_id)
        if kind == "awaiting-merge":
            previous = conn.execute(
                self._store.select(s.hub_node_poll)
                .where(
                    s.hub_node_poll.c.chunk_id == chunk_id,
                    s.hub_node_poll.c.node_id == node_id,
                    s.hub_node_poll.c.epoch == epoch,
                )
                .order_by(s.hub_node_poll.c.id.desc())
                .limit(1)
            ).first()
            if previous is not None and previous.kind == kind:
                conn.execute(
                    self._store.update(s.hub_node_poll)
                    .where(s.hub_node_poll.c.id == previous.id)
                    .values(last_polled_at=at, next_poll_at=next_poll_at)
                )
                return
        conn.execute(
            self._store.insert(s.hub_node_poll).values(
                chunk_id=chunk_id, node_id=node_id, epoch=epoch, kind=kind, polled_at=at, next_poll_at=next_poll_at
            )
        )


_hub_exec_conforms: type[IWriteChunkHubExecRepository] = ChunkHubExecStore
