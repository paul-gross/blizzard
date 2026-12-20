"""SQLAlchemy adapter for the transcript segment ledger repository seam (package-private)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, Row, func

from winter_fleet.foundation.ids import Id, IdPrefix
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.store.batching import id_batches
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.store.internal.base import (
    NO_NORMALIZER_VERSION,
    insert_outbox_row,
    insert_outbox_rows,
    lease_select,
)
from winter_fleet.runner.store.internal.transactions import connection_for, connection_in, lease_write_in
from winter_fleet.runner.store.schema import leases, transcript_outbound_buffer, transcript_segments
from winter_fleet.runner.store.scoped import RunnerStoreConnections
from winter_fleet.runner.transactions import LockedRunnerTransaction, RunnerReadTransaction, RunnerTransaction
from winter_fleet.runner.transcripts.ledger import (
    BufferedTranscriptDelta,
    IWriteTranscriptLedgerRepository,
    TranscriptBackfillLease,
    TranscriptSegmentState,
    TruncationMark,
)

#: The area whose tables this module writes, matched against each table's ``info["owner"]``.
AREA = "transcripts"

_log = get_logger("winter_fleet.runner.store")


def _enqueue_final(store: RunnerStoreConnections, conn: Connection, segment: Any, *, at: datetime) -> None:
    """Enqueue a marker noting ``segment`` is finalized — a minimal row; the wire-shaped
    ``TranscriptSegmentRecord`` itself is rendered at the drain boundary from the ledger row
    (``bzh:dependency-inversion``). Ships unconditionally."""
    payload = json.dumps({"segment_id": str(segment.segment_id)})
    insert_outbox_row(
        store,
        conn,
        transcript_outbound_buffer,
        segment_id=str(segment.segment_id),
        chunk_id=str(segment.chunk_id),
        final=True,
        payload=payload,
        payload_bytes=len(payload.encode()),
        created_at=at,
    )


class TranscriptLedgerStore:
    """Read-write transcript segment ledger adapter over the runner store engine."""

    def __init__(self, store: RunnerStoreConnections) -> None:
        self._store = store

    # --- reads --------------------------------------------------------------

    def transcript_segment(self, segment_id: str) -> TranscriptSegmentState | None:
        rows = self._store.all(
            self._store.select(transcript_segments).where(transcript_segments.c.segment_id == segment_id)
        )
        return self._row_to_transcript_segment(rows[0]) if rows else None

    def transcript_segments(self, segment_ids: Sequence[str]) -> dict[str, TranscriptSegmentState]:
        if not segment_ids:
            return {}
        result: dict[str, TranscriptSegmentState] = {}
        for batch in id_batches(segment_ids):
            stmt = self._store.select(transcript_segments).where(transcript_segments.c.segment_id.in_(batch))
            for r in self._store.all(stmt):
                row = self._row_to_transcript_segment(r)
                result[row.segment_id] = row
        return result

    def open_transcript_segments(self) -> list[TranscriptSegmentState]:
        stmt = (
            self._store.select(transcript_segments)
            .where(transcript_segments.c.finalized_at.is_(None))
            .order_by(transcript_segments.c.segment_id)
        )
        return [self._row_to_transcript_segment(r) for r in self._store.all(stmt)]

    def open_transcript_segments_for_lease(
        self, lease_id: str, *, transaction: RunnerReadTransaction | None = None
    ) -> list[TranscriptSegmentState]:
        stmt = (
            self._store.select(transcript_segments)
            .where(transcript_segments.c.lease_id == lease_id)
            .where(transcript_segments.c.finalized_at.is_(None))
            .order_by(transcript_segments.c.segment_id)
        )
        with connection_in(self._store, transaction, "open_transcript_segments_for_lease") as conn:
            rows = conn.execute(stmt).all()
        return [self._row_to_transcript_segment(r) for r in rows]

    def transcript_segments_for_chunk(self, chunk_id: str) -> list[TranscriptSegmentState]:
        stmt = (
            self._store.select(transcript_segments)
            .where(transcript_segments.c.chunk_id == chunk_id)
            .order_by(transcript_segments.c.stamped_at, transcript_segments.c.segment_id)
        )
        return [self._row_to_transcript_segment(r) for r in self._store.all(stmt)]

    def chunk_transcript_shipped_bytes(self, chunk_ids: Sequence[str]) -> dict[str, int]:
        if not chunk_ids:
            return {}
        result: dict[str, int] = {}
        with self._store.connect() as conn:
            for batch in id_batches(chunk_ids):
                stmt = (
                    self._store.select(
                        transcript_segments,
                        transcript_segments.c.chunk_id,
                        func.sum(transcript_segments.c.shipped_bytes).label("total"),
                    )
                    .where(transcript_segments.c.chunk_id.in_(batch))
                    .group_by(transcript_segments.c.chunk_id)
                )
                for row in conn.execute(stmt):
                    result[str(row.chunk_id)] = int(row.total)
        return result

    def outstanding_transcript_buffer_bytes(self) -> int:
        stmt = self._store.select(
            transcript_outbound_buffer, func.coalesce(func.sum(transcript_outbound_buffer.c.payload_bytes), 0)
        ).where(transcript_outbound_buffer.c.acked_at.is_(None))
        with self._store.connect() as conn:
            return int(conn.execute(stmt).scalar_one())

    def has_unshipped_transcript_content(self, chunk_id: str) -> bool:
        stmt = (
            self._store.select(transcript_outbound_buffer, transcript_outbound_buffer.c.seq)
            .where(transcript_outbound_buffer.c.chunk_id == chunk_id)
            .where(transcript_outbound_buffer.c.acked_at.is_(None))
            .where(transcript_outbound_buffer.c.final.is_(False))
            .limit(1)
        )
        return bool(self._store.all(stmt))

    def pending_transcript_outbound(self, *, limit: int | None = None) -> list[BufferedTranscriptDelta]:
        stmt = (
            self._store.select(transcript_outbound_buffer)
            .where(transcript_outbound_buffer.c.acked_at.is_(None))
            .order_by(transcript_outbound_buffer.c.seq)
        )
        if limit is not None:
            stmt = stmt.limit(limit)
        return [
            BufferedTranscriptDelta(
                seq=int(r.seq),
                final=bool(r.final),
                segment_id=str(r.segment_id),
                chunk_id=str(r.chunk_id),
                payload=str(r.payload),
                created_at=r.created_at,
            )
            for r in self._store.all(stmt)
        ]

    def transcript_backfill_leases(self) -> list[TranscriptBackfillLease]:
        # Correlated EXISTS on the session, not the lease: several leases share one
        # resumed session, and any segment for it means the session is already imported.
        has_segment = self._store.exists(
            transcript_segments,
            transcript_segments.c.session_id == leases.c.session_id,
            transcript_segments.c.harness_id == leases.c.harness_id,
        )
        stmt = (
            lease_select(self._store)
            .add_columns(has_segment.label("has_segment"))
            .where(leases.c.session_id.is_not(None))
            .order_by(leases.c.created_at, leases.c.lease_id)
        )
        return [
            TranscriptBackfillLease(
                lease_id=str(r.lease_id),
                chunk_id=str(r.chunk_id),
                node_id=str(r.node_id),
                epoch=int(r.epoch),
                session_id=str(r.session_id),
                harness_id=str(r.harness_id),
                has_segment=bool(r.has_segment),
            )
            for r in self._store.all(stmt)
        ]

    # --- writes -------------------------------------------------------------

    def mark_transcript_record_truncated(self, segment_id: str, *, reason: str, severity: int) -> bool:
        with self._store.begin() as conn:
            row = conn.execute(
                self._store.select(
                    transcript_segments,
                    transcript_segments.c.truncated_reason,
                    transcript_segments.c.truncated_reason_severity,
                    transcript_segments.c.truncated_reasons_warned,
                ).where(transcript_segments.c.segment_id == segment_id)
            ).first()
            if row is None:
                return False
            current_reason, current_severity, warned_json = (
                row.truncated_reason,
                row.truncated_reason_severity,
                row.truncated_reasons_warned,
            )
            # The read-modify-write stays in this one transaction; `TruncationMark` decides.
            mark = TruncationMark(
                current_reason=current_reason,
                current_severity=current_severity,
                reasons_warned=tuple(json.loads(warned_json)) if warned_json is not None else (),
            )
            update = mark.apply(reason, severity)
            values: dict[str, Any] = {}
            if update.reasons_warned is not None:
                values["truncated_reasons_warned"] = json.dumps(list(update.reasons_warned))
            if update.truncated_reason is not None:
                values["truncated_reason"] = update.truncated_reason
                values["truncated_reason_severity"] = update.truncated_reason_severity
            if values:
                conn.execute(
                    self._store.update(transcript_segments)
                    .where(transcript_segments.c.segment_id == segment_id)
                    .values(**values)
                )
        changed = update.newly_warned
        if changed:
            _log.warning("transcript record truncated", segment_id=segment_id, reason=reason)
        return changed

    def stop_transcript_segment_shipping(self, segment_id: str, *, reason: str) -> bool:
        with self._store.begin() as conn:
            # `IS NULL` guards on `shipping_stopped_reason` and `finalized_at` (`SEGMENT_TRANSITIONS`).
            result = conn.execute(
                self._store.update(transcript_segments)
                .where(transcript_segments.c.segment_id == segment_id)
                .where(transcript_segments.c.shipping_stopped_reason.is_(None))
                .where(transcript_segments.c.finalized_at.is_(None))
                .values(shipping_stopped_reason=reason)
            )
        changed = result.rowcount > 0
        if changed:
            _log.warning("transcript segment stopped shipping", segment_id=segment_id, reason=reason)
        return changed

    def mark_sidechain_dropped_warned(self, segment_id: str, *, agent_id: str | None) -> bool:
        with self._store.begin() as conn:
            row = conn.execute(
                self._store.select(transcript_segments, transcript_segments.c.sidechain_warned_agents).where(
                    transcript_segments.c.segment_id == segment_id
                )
            ).first()
            warned: list[str | None] = json.loads(row[0]) if row is not None and row[0] is not None else []
            if agent_id in warned:
                return False
            warned.append(agent_id)
            conn.execute(
                self._store.update(transcript_segments)
                .where(transcript_segments.c.segment_id == segment_id)
                .values(sidechain_warned_agents=json.dumps(warned))
            )
        _log.warning("transcript segment dropped an unlinked sidechain", segment_id=segment_id, agent_id=agent_id)
        return True

    def record_transcript_deltas(
        self,
        *,
        segment_id: str,
        chunk_id: str,
        cursor: str | None,
        shipped_bytes: int,
        shipped_turns: int,
        normalizer_version: str,
        harness_version: str | None,
        payloads: list[str],
        created_at: datetime,
        agent_tool_use_ids: dict[str, str] | None = None,
    ) -> list[int]:
        with self._store.begin() as conn:
            if not self._accepts_content(conn, segment_id):
                return []
            conn.execute(
                self._store.update(transcript_segments)
                .where(transcript_segments.c.segment_id == segment_id)
                .values(
                    cursor=cursor,
                    shipped_bytes=shipped_bytes,
                    shipped_turns=shipped_turns,
                    normalizer_version=normalizer_version,
                    harness_version=harness_version,
                    **self._merged_agent_tool_use_ids(conn, segment_id, agent_tool_use_ids),
                )
            )
            seqs = insert_outbox_rows(
                self._store,
                conn,
                transcript_outbound_buffer,
                [
                    {
                        "segment_id": segment_id,
                        "chunk_id": chunk_id,
                        "final": False,
                        "payload": payload,
                        "payload_bytes": len(payload.encode()),
                        "created_at": created_at,
                    }
                    for payload in payloads
                ],
            )
        return seqs

    def open_transcript_segment(
        self,
        *,
        chunk_id: str,
        node_id: str,
        epoch: int,
        generation: int,
        lease_id: str,
        stamped_at: datetime,
        session: SessionReference,
        supersedes: str | None = None,
        spawn_cwd: str | None = None,
        continues_session: bool = False,
        model: str | None = None,
        effort: str | None = None,
        transaction: RunnerTransaction | None = None,
    ) -> str:
        segment_id = Id.mint_at(IdPrefix.SEGMENT, stamped_at).value
        with lease_write_in(self._store, transaction, lease_id, "open_transcript_segment") as conn:
            cursor = self._continue_session(conn, chunk_id, session, at=stamped_at) if continues_session else None
            conn.execute(
                self._store.insert(transcript_segments).values(
                    segment_id=segment_id,
                    chunk_id=chunk_id,
                    node_id=node_id,
                    epoch=epoch,
                    generation=generation,
                    lease_id=lease_id,
                    session_id=session.session_id,
                    harness_id=session.harness_id,
                    cursor=cursor,
                    shipped_bytes=0,
                    shipped_turns=0,
                    normalizer_version=NO_NORMALIZER_VERSION,
                    harness_version=None,
                    model=model,
                    effort=effort,
                    spawn_cwd=spawn_cwd,
                    truncated_reason=None,
                    shipping_stopped_reason=None,
                    supersedes=supersedes,
                    finalized_at=None,
                    stamped_at=stamped_at,
                )
            )
        _log.info(
            "transcript segment opened",
            segment_id=segment_id,
            lease_id=lease_id,
            session_id=session.session_id,
            harness_id=session.harness_id,
        )
        return segment_id

    def _continue_session(
        self, conn: Connection, chunk_id: str, session: SessionReference, *, at: datetime
    ) -> str | None:
        """The cursor a resumed session's newest segment reached, finalizing that segment when still open. The
        cross-lease case finds its predecessor already finalized, so this reads regardless of finalization."""
        prior = conn.execute(
            self._store.select(transcript_segments)
            .where(transcript_segments.c.chunk_id == chunk_id)
            .where(transcript_segments.c.session_id == session.session_id)
            .where(transcript_segments.c.harness_id == session.harness_id)
            # `segment_id` tie-breaks `stamped_at` (`bzh:sql-portable`) — a same-instant
            # pair would otherwise pick nondeterministically across backends.
            .order_by(transcript_segments.c.stamped_at.desc(), transcript_segments.c.segment_id.desc())
            .limit(1)
        ).one_or_none()
        if prior is None:
            return None
        if prior.finalized_at is None:
            conn.execute(
                self._store.update(transcript_segments)
                .where(transcript_segments.c.segment_id == prior.segment_id)
                .values(finalized_at=at)
            )
            _enqueue_final(self._store, conn, prior, at=at)
        return str(prior.cursor) if prior.cursor is not None else None

    def finalize_transcript_segment(
        self, segment_id: str, *, finalized_at: datetime, transaction: LockedRunnerTransaction | None = None
    ) -> bool:
        with connection_in(self._store, transaction, "finalize_transcript_segment", write=True) as conn:
            # The open-only guard and the marker share this transaction, so a second call
            # can neither re-finalize nor enqueue a second final row.
            segment = conn.execute(
                self._store.select(transcript_segments)
                .where(transcript_segments.c.segment_id == segment_id)
                .where(transcript_segments.c.finalized_at.is_(None))
            ).one_or_none()
            if segment is None:
                return False
            if transaction is not None:
                connection_for(self._store, transaction, lease=str(segment.lease_id))
            conn.execute(
                self._store.update(transcript_segments)
                .where(transcript_segments.c.segment_id == segment_id)
                .values(finalized_at=finalized_at)
            )
            _enqueue_final(self._store, conn, segment, at=finalized_at)
        _log.info("transcript segment finalized", segment_id=segment_id)
        return True

    def advance_transcript_cursor(
        self,
        segment_id: str,
        *,
        cursor: str,
        normalizer_version: str,
        harness_version: str | None,
        agent_tool_use_ids: dict[str, str] | None = None,
    ) -> None:
        with self._store.begin() as conn:
            if not self._accepts_content(conn, segment_id):
                return
            conn.execute(
                self._store.update(transcript_segments)
                .where(transcript_segments.c.segment_id == segment_id)
                .values(
                    cursor=cursor,
                    normalizer_version=normalizer_version,
                    harness_version=harness_version,
                    **self._merged_agent_tool_use_ids(conn, segment_id, agent_tool_use_ids),
                )
            )

    def ack_transcript_outbound(self, seq: int, *, acked_at: datetime) -> None:
        self.ack_transcript_outbound_batch([seq], acked_at=acked_at)

    def ack_transcript_outbound_batch(self, seqs: list[int], *, acked_at: datetime) -> None:
        with self._store.begin() as conn:
            # Non-final rows are pruned outright, nothing reading an acked one; a final
            # marker stays, acked in place — its row is the exactly-once receipt.
            conn.execute(
                self._store.delete(transcript_outbound_buffer)
                .where(transcript_outbound_buffer.c.seq.in_(seqs))
                .where(transcript_outbound_buffer.c.final.is_(False))
            )
            # Only `acked_at IS NULL` markers take the update.
            conn.execute(
                self._store.update(transcript_outbound_buffer)
                .where(transcript_outbound_buffer.c.seq.in_(seqs))
                .where(transcript_outbound_buffer.c.final.is_(True))
                .where(transcript_outbound_buffer.c.acked_at.is_(None))
                .values(acked_at=acked_at)
            )

    def _accepts_content(self, conn: Connection, segment_id: str) -> bool:
        """Whether the segment, read in the caller's transaction, takes a content write — a
        finalized one takes none. An unknown id is left to the write itself."""
        row = conn.execute(
            self._store.select(transcript_segments, transcript_segments.c.finalized_at).where(
                transcript_segments.c.segment_id == segment_id
            )
        ).first()
        return row is None or row.finalized_at is None  # open: SEGMENT_TRANSITIONS lets "ship" write

    # --- shared helpers -------------------------------------------------------

    @staticmethod
    def _row_to_transcript_segment(r: Row[Any]) -> TranscriptSegmentState:
        return TranscriptSegmentState(
            segment_id=str(r.segment_id),
            chunk_id=str(r.chunk_id),
            node_id=str(r.node_id),
            epoch=int(r.epoch),
            generation=int(r.generation),
            lease_id=str(r.lease_id),
            session_id=str(r.session_id),
            harness_id=str(r.harness_id),
            cursor=str(r.cursor) if r.cursor is not None else None,
            shipped_bytes=int(r.shipped_bytes),
            shipped_turns=int(r.shipped_turns),
            normalizer_version=str(r.normalizer_version),
            harness_version=str(r.harness_version) if r.harness_version is not None else None,
            model=str(r.model) if r.model is not None else None,
            effort=str(r.effort) if r.effort is not None else None,
            spawn_cwd=str(r.spawn_cwd) if r.spawn_cwd is not None else None,
            truncated_reason=str(r.truncated_reason) if r.truncated_reason is not None else None,
            shipping_stopped_reason=str(r.shipping_stopped_reason) if r.shipping_stopped_reason is not None else None,
            supersedes=str(r.supersedes) if r.supersedes is not None else None,
            finalized_at=r.finalized_at,
            stamped_at=r.stamped_at,
            agent_tool_use_ids=json.loads(r.agent_tool_use_ids) if r.agent_tool_use_ids else {},
        )

    def _merged_agent_tool_use_ids(
        self, conn: Connection, segment_id: str, learned: dict[str, str] | None
    ) -> dict[str, str]:
        """The stored map merged with this window's pairs, as `values()` kwargs — empty when
        nothing was learned, so the column is left untouched rather than rewritten. Merged in
        the CALLER's transaction: a pair persisted without the cursor that read it re-learns
        nothing."""
        if not learned:
            return {}
        row = conn.execute(
            self._store.select(transcript_segments, transcript_segments.c.agent_tool_use_ids).where(
                transcript_segments.c.segment_id == segment_id
            )
        ).first()
        stored: dict[str, str] = json.loads(row[0]) if row is not None and row[0] else {}
        # Stored wins: the first window to name a pair saw the `tool_result` that defines it,
        # and a later re-read of the same result must not renumber an established link.
        return {"agent_tool_use_ids": json.dumps({**learned, **stored})}


_transcript_ledger_store_conforms: type[IWriteTranscriptLedgerRepository] = TranscriptLedgerStore
