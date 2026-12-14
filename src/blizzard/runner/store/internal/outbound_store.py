"""SQLAlchemy adapter for the outbound-buffer repository seam (package-private)."""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import Connection, and_, func, or_

from blizzard.runner.hub.outbound_buffer import (
    COMPLETION_KIND,
    SUBMISSION_KINDS,
    BufferedFact,
    IWriteOutboundRepository,
    OutboundFactEntry,
)
from blizzard.runner.store.internal.base import insert_outbox_row
from blizzard.runner.store.internal.transactions import connection_in
from blizzard.runner.store.schema import lease_closures, outbound_buffer, shell_attempt_events
from blizzard.runner.store.scoped import RunnerStoreConnections
from blizzard.runner.transactions import RunnerReadTransaction, RunnerTransaction


class OutboundStore:
    """Read-write outbound-buffer adapter over the runner store engine."""

    def __init__(self, store: RunnerStoreConnections) -> None:
        self._store = store

    def pending_submission_lease_ids(self, *, transaction: RunnerReadTransaction | None = None) -> set[str]:
        stmt = self._store.select(outbound_buffer, outbound_buffer.c.lease_id).where(
            and_(
                outbound_buffer.c.acked_at.is_(None),
                outbound_buffer.c.kind.in_(SUBMISSION_KINDS),
                outbound_buffer.c.lease_id.is_not(None),
            )
        )
        with connection_in(self._store, transaction, "pending_submission_lease_ids") as conn:
            return {str(r.lease_id) for r in conn.execute(stmt)}

    def submission_buffered(self, lease_id: str, *, transaction: RunnerReadTransaction | None = None) -> bool:
        stmt = self._store.select(outbound_buffer, outbound_buffer.c.seq).where(
            and_(outbound_buffer.c.lease_id == lease_id, outbound_buffer.c.kind.in_(SUBMISSION_KINDS))
        )
        with connection_in(self._store, transaction, "submission_buffered") as conn:
            return conn.execute(stmt.limit(1)).first() is not None

    def pending_shell_chunks(self, *, after: int, limit: int) -> dict[int, str]:
        st = self._store
        facts = outbound_buffer.c
        events = shell_attempt_events.c
        stmt = st.select(outbound_buffer, facts.seq, facts.chunk_id).where(
            facts.seq > after,
            facts.acked_at.is_(None),
            facts.kind == COMPLETION_KIND,
            facts.chunk_id.is_not(None),
            st.exists(shell_attempt_events, events.lease_id == facts.lease_id, events.kind == "submitted"),
            ~st.exists(lease_closures, lease_closures.c.lease_id == facts.lease_id),
        )
        return {int(row.seq): str(row.chunk_id) for row in st.all(stmt.order_by(facts.seq).limit(limit))}

    def pending_outbound(
        self,
        *,
        limit: int | None = None,
        after: int = 0,
        through: int | None = None,
        defer_submissions: set[str] | None = None,
    ) -> list[BufferedFact]:
        stmt = (
            self._store.select(outbound_buffer)
            .where(outbound_buffer.c.acked_at.is_(None), outbound_buffer.c.seq > after)
            .order_by(outbound_buffer.c.seq)
        )
        if through is not None:
            stmt = stmt.where(outbound_buffer.c.seq <= through)
        if defer_submissions:
            facts = outbound_buffer.c
            stmt = stmt.where(
                or_(
                    facts.kind.not_in(SUBMISSION_KINDS),
                    facts.chunk_id.is_(None),
                    facts.chunk_id.not_in(defer_submissions),
                )
            )
        if limit is not None:
            stmt = stmt.limit(limit)
        return [
            BufferedFact(
                seq=int(r.seq),
                kind=str(r.kind),
                chunk_id=str(r.chunk_id) if r.chunk_id is not None else None,
                lease_id=str(r.lease_id) if r.lease_id is not None else None,
                payload=str(r.payload),
                created_at=r.created_at,
            )
            for r in self._store.all(stmt)
        ]

    def pending_outbound_count(self) -> int:
        stmt = self._store.select(outbound_buffer, func.count()).where(outbound_buffer.c.acked_at.is_(None))
        rows = self._store.all(stmt)
        return int(rows[0][0]) if rows else 0

    def recent_outbound(self, limit: int) -> list[OutboundFactEntry]:
        stmt = self._store.select(outbound_buffer).order_by(outbound_buffer.c.seq.desc()).limit(limit)
        return [
            OutboundFactEntry(
                seq=int(r.seq),
                kind=str(r.kind),
                chunk_id=str(r.chunk_id) if r.chunk_id is not None else None,
                lease_id=str(r.lease_id) if r.lease_id is not None else None,
                created_at=r.created_at,
                acked_at=r.acked_at,
            )
            for r in self._store.all(stmt)
        ]

    def enqueue_outbound(
        self,
        *,
        kind: str,
        chunk_id: str | None,
        lease_id: str | None,
        payload: str,
        created_at: datetime,
        transaction: RunnerTransaction | None = None,
    ) -> int:
        values = {
            "kind": kind,
            "chunk_id": chunk_id,
            "lease_id": lease_id,
            "payload": payload,
            "created_at": created_at,
        }

        def enqueue(conn: Connection) -> int:
            if kind == COMPLETION_KIND and lease_id is not None:
                events = shell_attempt_events
                waiting = self._store.select(events).where(events.c.lease_id == lease_id, events.c.kind == "waiting")
                if conn.execute(waiting).first() is not None:
                    conn.execute(self._store.insert(events).values(lease_id=lease_id, kind="submitted", at=created_at))
            return insert_outbox_row(self._store, conn, outbound_buffer, **values)

        with connection_in(self._store, transaction, "enqueue_outbound", write=True) as conn:
            return enqueue(conn)

    def ack_shell_mint(self, seq: int, lease_id: str, *, disposition: str, acked_at: datetime) -> None:
        with self._store.begin() as conn:
            ack = conn.execute(
                self._store.update(outbound_buffer)
                .where(
                    outbound_buffer.c.seq == seq,
                    outbound_buffer.c.lease_id == lease_id,
                    outbound_buffer.c.acked_at.is_(None),
                )
                .values(acked_at=acked_at)
            )
            if ack.rowcount:
                conn.execute(
                    self._store.insert(shell_attempt_events).values(lease_id=lease_id, kind=disposition, at=acked_at)
                )

    def ack_outbound(self, seq: int, *, acked_at: datetime) -> None:
        self.ack_outbound_batch([seq], acked_at=acked_at)

    def ack_outbound_batch(self, seqs: list[int], *, acked_at: datetime) -> None:
        # Only `acked_at IS NULL` rows take the update (`OUTBOUND_TRANSITIONS`).
        with self._store.begin() as conn:
            conn.execute(
                self._store.update(outbound_buffer)
                .where(and_(outbound_buffer.c.seq.in_(seqs), outbound_buffer.c.acked_at.is_(None)))
                .values(acked_at=acked_at)
            )

    def prune_outbound(self, *, now: datetime, retention: timedelta) -> int:
        cutoff = now - retention
        with self._store.begin() as conn:
            # Read in the SAME transaction as the delete below, so a fact enqueued between
            # the two can never be missed as "no pending row" and pruned as if above none.
            floor = conn.execute(
                self._store.select(outbound_buffer, func.min(outbound_buffer.c.seq)).where(
                    outbound_buffer.c.acked_at.is_(None)
                )
            ).scalar_one()
            # A submission row stays while its lease has no closure: admission reads it as "the outcome is
            # settled", so pruning it would reopen the lease to declarations nothing would carry.
            stmt = self._store.delete(outbound_buffer).where(
                and_(
                    outbound_buffer.c.acked_at.is_not(None),
                    outbound_buffer.c.acked_at < cutoff,
                    or_(
                        outbound_buffer.c.kind.not_in(SUBMISSION_KINDS),
                        outbound_buffer.c.lease_id.is_(None),
                        self._store.exists(lease_closures, lease_closures.c.lease_id == outbound_buffer.c.lease_id),
                    ),
                )
            )
            if floor is not None:
                stmt = stmt.where(outbound_buffer.c.seq < floor)
            result = conn.execute(stmt)
        return result.rowcount


_outbound_store_conforms: type[IWriteOutboundRepository] = OutboundStore
