"""SQLAlchemy adapter for the runner-requeue-note seam (package-private).

Facts only (``bzh:facts-not-status``): each landed note appends one ``runner_requeue_notes`` row, never updated; nothing
here derives status. Timestamps arrive already stamped (``bzh:injected-clock``)."""

from __future__ import annotations

from datetime import datetime

from winter_fleet.hub.domain.chunk.ports.runner_requeues import IWriteChunkRunnerRequeuesRepository, RunnerRequeueNote
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction, ReadTransaction
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.scoped import ScopedConnections
from winter_fleet.hub.store.transactions import connection_for, connection_in

_t = s.runner_requeue_notes


class ChunkRunnerRequeuesStore:
    """Read-write adapter over ``runner_requeue_notes``."""

    def __init__(self, store: ScopedConnections) -> None:
        self._store = store

    def runner_requeues_for_chunk(
        self, chunk_id: str, *, transaction: ReadTransaction | None = None
    ) -> list[RunnerRequeueNote]:
        with connection_in(self._store, transaction, "runner_requeues_for_chunk") as conn:
            rows = conn.execute(
                self._store.select(_t, _t.c.runner_id, _t.c.requeued_at, _t.c.note)
                .where(_t.c.chunk_id == chunk_id)
                .order_by(_t.c.requeued_at, _t.c.id)
            )
            return [RunnerRequeueNote(runner_id=r.runner_id, requeued_at=r.requeued_at, note=r.note) for r in rows]

    def record_runner_requeue(
        self,
        chunk_id: str,
        *,
        runner_id: str,
        note: str,
        requeued_at: datetime,
        at: datetime,
        transaction: LockedTransaction,
    ) -> None:
        conn = connection_for(self._store, transaction, chunk=chunk_id)
        conn.execute(
            self._store.insert(_t).values(
                chunk_id=chunk_id, runner_id=runner_id, note=note, requeued_at=requeued_at, recorded_at=at
            )
        )


_runner_requeues_conforms: type[IWriteChunkRunnerRequeuesRepository] = ChunkRunnerRequeuesStore
