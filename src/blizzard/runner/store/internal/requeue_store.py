"""SQLAlchemy adapter for the requeue repository seam (package-private)."""

from __future__ import annotations

from datetime import datetime

import sqlalchemy as sa

from blizzard.foundation.logging import get_logger
from blizzard.runner.leases.closure import ESCALATION_REASONS
from blizzard.runner.leases.operator_requests import IWriteRequeueRepository
from blizzard.runner.operator.requeue import ChunkNotRequeueable, RequeueBlockedByOpenTakeover
from blizzard.runner.store.internal.base import (
    HELD_BINDING,
    LIVE_ESCALATION,
    UNCONSUMED_REQUEUE,
    UNRESOLVED_ESCALATION,
    Unclosed,
    insert_fact_row,
    lock_identity_row,
    pending_recovery,
    pending_release,
)
from blizzard.runner.store.schema import (
    binding_recoveries,
    binding_recovery_completions,
    binding_release_intents,
    env_bindings,
    lease_closures,
    leases,
    requeues,
    takeover_ends,
    takeovers,
)
from blizzard.runner.store.scoped import RunnerStoreConnections

_log = get_logger("blizzard.runner.store")


class RequeueStore:
    """Read-write requeue adapter over the runner store engine."""

    def __init__(self, store: RunnerStoreConnections) -> None:
        self._store = store

    def pending_requeue_chunk_ids(self) -> set[str]:
        stmt = (
            self._store.select(requeues, requeues.c.chunk_id).where(UNCONSUMED_REQUEUE.clause(self._store)).distinct()
        )
        return {str(r.chunk_id) for r in self._store.all(stmt)}

    def record_requeue(self, *, chunk_id: str, at: datetime, escalation_lease_id: str | None = None) -> None:
        with self._store.begin() as conn:
            lock_identity_row(conn, self._store)
            takeover = self._store.select(takeovers).where(
                takeovers.c.chunk_id == chunk_id,
                Unclosed(takeovers.c.takeover_id, takeover_ends.c.takeover_id).clause(self._store),
            )
            if conn.execute(takeover).first() is not None:
                raise RequeueBlockedByOpenTakeover(f"chunk {chunk_id} has an open takeover")
            pending = self._store.select(binding_recoveries).where(
                binding_recoveries.c.chunk_id == chunk_id, pending_recovery(self._store)
            )
            release_pending = self._store.select(binding_release_intents).where(
                binding_release_intents.c.chunk_id == chunk_id, pending_release(self._store)
            )
            held = self._store.select(env_bindings).where(
                env_bindings.c.chunk_id == chunk_id, HELD_BINDING.clause(self._store)
            )
            completed_recovery = self._store.select(binding_recovery_completions).where(
                binding_recovery_completions.c.chunk_id == chunk_id
            )
            if (
                conn.execute(pending).first() is not None
                or conn.execute(release_pending).first() is not None
                or (conn.execute(completed_recovery).first() is not None and conn.execute(held).first() is None)
            ):
                raise ChunkNotRequeueable(f"chunk {chunk_id} no longer holds its binding or is recovering")
            if escalation_lease_id is not None:
                escalation = self._store.select(
                    sa.join(lease_closures, leases, leases.c.lease_id == lease_closures.c.lease_id)
                ).where(
                    lease_closures.c.lease_id == escalation_lease_id,
                    lease_closures.c.chunk_id == chunk_id,
                    lease_closures.c.reason.in_(sorted(ESCALATION_REASONS)),
                    LIVE_ESCALATION.clause(self._store),
                    UNRESOLVED_ESCALATION.clause(self._store),
                )
                if conn.execute(escalation).first() is None or conn.execute(held).first() is None:
                    raise ChunkNotRequeueable(f"chunk {chunk_id}'s escalation or binding changed")
            insert_fact_row(self._store, conn, requeues, chunk_id=chunk_id, requeued_at=at)
        _log.info("chunk requeued locally", chunk_id=chunk_id)


_requeue_store_conforms: type[IWriteRequeueRepository] = RequeueStore
