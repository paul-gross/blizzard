"""SQLAlchemy adapter for the requeue repository seam (package-private)."""

from __future__ import annotations

from datetime import datetime

from winter_fleet.foundation.logging import get_logger
from winter_fleet.runner.leases.operator_requests import IWriteRequeueRepository
from winter_fleet.runner.store.internal.base import UNCONSUMED_REQUEUE, insert_fact_row
from winter_fleet.runner.store.internal.transactions import connection_for_runner
from winter_fleet.runner.store.schema import requeues
from winter_fleet.runner.store.scoped import RunnerStoreConnections
from winter_fleet.runner.transactions import LockedRunnerTransaction

#: The area whose tables this module writes, matched against each table's ``info["owner"]``.
AREA = "requeues"

_log = get_logger("winter_fleet.runner.store")


class RequeueStore:
    """Read-write requeue adapter over the runner store engine."""

    def __init__(self, store: RunnerStoreConnections) -> None:
        self._store = store

    def pending_requeue_chunk_ids(self) -> set[str]:
        stmt = (
            self._store.select(requeues, requeues.c.chunk_id).where(UNCONSUMED_REQUEUE.clause(self._store)).distinct()
        )
        return {str(r.chunk_id) for r in self._store.all(stmt)}

    def record_requeue(self, *, chunk_id: str, at: datetime, transaction: LockedRunnerTransaction) -> None:
        conn = connection_for_runner(self._store, transaction)
        insert_fact_row(self._store, conn, requeues, chunk_id=chunk_id, requeued_at=at)
        _log.info("chunk requeued locally", chunk_id=chunk_id)


_requeue_store_conforms: type[IWriteRequeueRepository] = RequeueStore
