"""SQLAlchemy adapter for the transcript-segment seam (package-private).

All ``sqlalchemy`` and ``zlib`` usage is confined here (``bzh:dependency-inversion``) —
the domain hands this adapter plain turns JSON text and reads plain turns JSON text
back; compression is a storage detail the domain never sees."""

from __future__ import annotations

import hashlib
import itertools
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, Insert, Row, Select, Update, func

from winter_fleet.foundation.roles import adapter_model
from winter_fleet.foundation.store.batching import id_batches
from winter_fleet.hub.domain.chunk.ports.fence import EpochOwner
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction, Transaction
from winter_fleet.hub.domain.observability.transcripts import (
    EncodedTurns,
    IWriteTranscriptSegments,
    NaturalKeyState,
    SegmentRecordContent,
    SegmentSummary,
    TranscriptSlice,
    lost_turns,
    transcript_chunk_lock,
    transcript_lane_lock,
)
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.scoped import ScopedConnections, ScopedStatements
from winter_fleet.hub.store.transactions import connection_for, connection_in

# --- statements: nothing below executes a statement built elsewhere, so the unit tier
# compiles the real ones under both dialects (`bzh:sql-portable`).


def content_digest(*, turn_range_start: int, rejected: bool, content: bytes | None) -> str:
    """One record's own fingerprint of ``(turn_range_start, rejected, content)``
    — computed here, by the same statement that writes those columns,
    so a bulk candidacy read can compare stored digests without ever reading `content`.
    The migration that backfilled ``content_digest`` restates this formula frozen
    (``bzh:frozen-revisions``); a future change here does not reach already-migrated rows."""
    digest = hashlib.sha256()
    digest.update(str(turn_range_start).encode("utf-8"))
    digest.update(b"\x00")
    digest.update(b"1" if rejected else b"0")
    digest.update(b"\x00")
    digest.update(content or b"")
    digest.update(b"\x01")
    return digest.hexdigest()


def _identity_values(record: TranscriptSlice) -> dict[str, object]:
    return {
        "segment_id": record.segment_id,
        "chunk_id": record.chunk_id,
        "node_id": record.node_id,
        "epoch": record.epoch,
        "spawn_generation": record.spawn_generation,
        "runner_id": record.runner_id,
        "turn_range_start": record.turn_range_start,
        "turn_range_end": record.turn_range_end,
        "final": record.final,
        "harness_id": record.harness_id,
        "normalizer_version": record.normalizer_version,
        "harness_version": record.harness_version,
        "model": record.model,
        "effort": record.effort,
        "spawn_cwd": record.spawn_cwd,
        "record_truncated": record.record_truncated,
        "supersedes": record.supersedes,
    }


def segments_for_chunk_stmt(stmts: ScopedStatements, chunk_id: str) -> Select[Any]:
    c = s.transcript_segments.c
    return (
        stmts.select(
            s.transcript_segments,
            c.segment_id,
            c.node_id,
            c.epoch,
            c.spawn_generation,
            c.turn_range_start,
            c.turn_range_end,
            c.final,
            c.rejected,
            c.record_truncated,
            c.byte_count,
            c.harness_id,
            c.normalizer_version,
            c.harness_version,
            c.received_at,
        )
        .where(s.transcript_segments.c.chunk_id == chunk_id)
        .order_by(s.transcript_segments.c.segment_id, s.transcript_segments.c.turn_range_start)
    )


def records_for_segment_stmt(stmts: ScopedStatements, chunk_id: str, segment_id: str) -> Select[Any]:
    return (
        stmts.select(s.transcript_segments)
        .where(
            s.transcript_segments.c.chunk_id == chunk_id,
            s.transcript_segments.c.segment_id == segment_id,
        )
        .order_by(s.transcript_segments.c.turn_range_start)
    )


def lease_runner_ids_stmt(stmts: ScopedStatements, chunk_id: str, node_id: str, epoch: int) -> Select[Any]:
    return stmts.select(s.transcript_segments, s.transcript_segments.c.runner_id).where(
        s.transcript_segments.c.chunk_id == chunk_id,
        s.transcript_segments.c.node_id == node_id,
        s.transcript_segments.c.epoch == epoch,
    )


def _superseded_segment_ids(
    stmts: ScopedStatements, chunk_id: str, node_id: str, epoch: int, runner_id: str
) -> Select[Any]:
    """Every segment id some OTHER segment of this lease declares it replaces.
    Scoped to the lease rather than global: a pointer only ever names a sibling of its own.
    Deliberately not named ``_stmt`` — it is only ever a subquery, never executed on its own,
    and the compile sweep enumerates exactly the builders the store executes."""
    return (
        stmts.select(s.transcript_segments, s.transcript_segments.c.supersedes)
        .where(
            s.transcript_segments.c.chunk_id == chunk_id,
            s.transcript_segments.c.node_id == node_id,
            s.transcript_segments.c.epoch == epoch,
            s.transcript_segments.c.runner_id == runner_id,
            s.transcript_segments.c.supersedes.is_not(None),
        )
        .distinct()
    )


def records_for_lease_stmt(
    stmts: ScopedStatements, chunk_id: str, node_id: str, epoch: int, runner_id: str
) -> Select[Any]:
    """A lease's records, superseded segments dropped. The key here is the LEASE, not the
    segment, so a re-ship — which reuses its source's whole lease key — would otherwise
    concatenate both copies and leave `truncated` true forever off the replaced one."""
    return (
        stmts.select(s.transcript_segments)
        .where(
            s.transcript_segments.c.chunk_id == chunk_id,
            s.transcript_segments.c.node_id == node_id,
            s.transcript_segments.c.epoch == epoch,
            s.transcript_segments.c.runner_id == runner_id,
            s.transcript_segments.c.segment_id.not_in(
                _superseded_segment_ids(stmts, chunk_id, node_id, epoch, runner_id)
            ),
        )
        .order_by(
            s.transcript_segments.c.spawn_generation,
            s.transcript_segments.c.segment_id,
            s.transcript_segments.c.turn_range_start,
        )
    )


def high_water_stmt(stmts: ScopedStatements, runner_id: str) -> Select[Any]:
    return stmts.select(s.transcript_high_water, s.transcript_high_water.c.seq).where(
        s.transcript_high_water.c.runner_id == runner_id
    )


def high_water_owner_stmt(stmts: ScopedStatements, runner_id: str) -> Select[Any]:
    return stmts.select(s.transcript_high_water, s.transcript_high_water.c.runner_id).where(
        s.transcript_high_water.c.runner_id == runner_id
    )


def natural_key_state_stmt(stmts: ScopedStatements, segment_id: str, turn_range_start: int) -> Select[Any]:
    return stmts.select(s.transcript_segments, s.transcript_segments.c.rejected).where(
        s.transcript_segments.c.segment_id == segment_id,
        s.transcript_segments.c.turn_range_start == turn_range_start,
    )


def epoch_owners_stmt(stmts: ScopedStatements, chunk_ids: Sequence[str], epochs: Sequence[int]) -> Select[Any]:
    """The owners of ``chunk_ids`` at any of ``epochs`` — a superset of the pairs asked for,
    since a row-value ``IN`` is not portable (`bzh:sql-portable`)."""
    return stmts.select(
        s.epoch_owners, s.epoch_owners.c.chunk_id, s.epoch_owners.c.epoch, s.epoch_owners.c.runner_id
    ).where(s.epoch_owners.c.chunk_id.in_(chunk_ids), s.epoch_owners.c.epoch.in_(epochs))


def chunk_stored_bytes_stmt(stmts: ScopedStatements, chunk_id: str) -> Select[Any]:
    total = func.coalesce(func.sum(s.transcript_segments.c.byte_count), 0)
    return stmts.select(s.transcript_segments, total).where(
        s.transcript_segments.c.chunk_id == chunk_id,
        s.transcript_segments.c.rejected.is_(False),
    )


def runner_window_bytes_stmt(stmts: ScopedStatements, runner_id: str, since: datetime) -> Select[Any]:
    total = func.coalesce(func.sum(s.transcript_segments.c.byte_count), 0)
    return stmts.select(s.transcript_segments, total).where(
        s.transcript_segments.c.runner_id == runner_id,
        s.transcript_segments.c.received_at >= since,
    )


def insert_high_water_stmt(stmts: ScopedStatements, runner_id: str, *, seq: int, at: datetime) -> Insert:
    return stmts.insert(s.transcript_high_water).values(runner_id=runner_id, seq=seq, updated_at=at)


def update_high_water_stmt(stmts: ScopedStatements, runner_id: str, *, seq: int, at: datetime) -> Update:
    return (
        stmts.update(s.transcript_high_water)
        .where(s.transcript_high_water.c.runner_id == runner_id)
        .values(seq=seq, updated_at=at)
    )


def insert_accepted_stmt(
    stmts: ScopedStatements, record: TranscriptSlice, *, byte_count: int, codec: str, content: bytes, at: datetime
) -> Insert:
    return stmts.insert(s.transcript_segments).values(
        **_identity_values(record),
        rejected=False,
        rejection_reason=None,
        byte_count=byte_count,
        codec=codec,
        content=content,
        received_at=at,
        content_digest=content_digest(turn_range_start=record.turn_range_start, rejected=False, content=content),
    )


def insert_rejected_stmt(
    stmts: ScopedStatements, record: TranscriptSlice, *, byte_count: int, reason: str, at: datetime
) -> Insert:
    return stmts.insert(s.transcript_segments).values(
        **_identity_values(record),
        rejected=True,
        rejection_reason=reason,
        byte_count=byte_count,
        codec=None,
        content=None,
        received_at=at,
        content_digest=content_digest(turn_range_start=record.turn_range_start, rejected=True, content=None),
    )


def _natural_key_rejected_row(stmts: ScopedStatements, record: TranscriptSlice) -> Update:
    return stmts.update(s.transcript_segments).where(
        s.transcript_segments.c.segment_id == record.segment_id,
        s.transcript_segments.c.turn_range_start == record.turn_range_start,
        s.transcript_segments.c.rejected.is_(True),
    )


def update_to_accepted_stmt(
    stmts: ScopedStatements, record: TranscriptSlice, *, byte_count: int, codec: str, content: bytes, at: datetime
) -> Update:
    # Re-adjudication refreshes: a re-offer's identity fields replace the original rejected
    # offer's, same as an insert; the WHERE-matched natural key is a no-op here.
    return _natural_key_rejected_row(stmts, record).values(
        **_identity_values(record),
        rejected=False,
        rejection_reason=None,
        byte_count=byte_count,
        codec=codec,
        content=content,
        received_at=at,
        content_digest=content_digest(turn_range_start=record.turn_range_start, rejected=False, content=content),
    )


def update_still_rejected_stmt(
    stmts: ScopedStatements, record: TranscriptSlice, *, byte_count: int, reason: str, at: datetime
) -> Update:
    # Re-adjudication refreshes: see `update_to_accepted_stmt`. `byte_count` replaces rather than
    # accumulates — why, in tests/unit/hub/store/internal/test_transcript_segment_store.py.
    return _natural_key_rejected_row(stmts, record).values(
        **_identity_values(record),
        rejection_reason=reason,
        byte_count=byte_count,
        received_at=at,
        content_digest=content_digest(turn_range_start=record.turn_range_start, rejected=True, content=None),
    )


#: The one codec an accepted record's content is stored under.
_CODEC = "zlib"


@adapter_model
@dataclass(frozen=True)
class _StoredTurns:
    """This store's :class:`EncodedTurns`: the content an accepted write stores, and its codec."""

    codec: str
    content: bytes


def _stored_turns(turns: EncodedTurns) -> _StoredTurns:
    if not isinstance(turns, _StoredTurns):
        raise TypeError("turns were not encoded by the transcript segment store")
    return turns


class TranscriptSegmentStore:
    """Read-write transcript-segment adapter over the hub store engine."""

    def __init__(self, store: ScopedConnections) -> None:
        self._store = store

    # --- reads ----------------------------------------------------------------

    def segments_for_chunk(self, chunk_id: str) -> list[SegmentSummary]:
        with self._store.read("segments_for_chunk") as conn:
            rows = conn.execute(segments_for_chunk_stmt(self._store, chunk_id)).all()
        return [
            self._index_row(segment_id, list(group))
            for segment_id, group in itertools.groupby(rows, key=lambda r: r.segment_id)
        ]

    def records_for_segment(self, chunk_id: str, segment_id: str) -> list[SegmentRecordContent]:
        with self._store.read("records_for_segment") as conn:
            rows = conn.execute(records_for_segment_stmt(self._store, chunk_id, segment_id)).all()
        return [
            SegmentRecordContent(
                turn_range_start=row.turn_range_start,
                turn_range_end=row.turn_range_end,
                final=row.final,
                rejected=row.rejected,
                record_truncated=bool(row.record_truncated),  # NULL (pre-column row) reads as False
                turns_json=self._decompress(row.content, row.codec) if row.content is not None else "[]",
            )
            for row in rows
        ]

    def runner_id_for_lease(self, chunk_id: str, node_id: str, epoch: int) -> str | None:
        """The single ``runner_id`` on a lease's stored segments; more than one raises
        (``tests/unit/hub/store/internal/test_transcript_segment_store.py::test_runner_id_for_lease_raises_when_two_runners_hold_the_same_lease_key``)."""
        with self._store.read("runner_id_for_lease") as conn:
            rows = conn.execute(lease_runner_ids_stmt(self._store, chunk_id, node_id, epoch)).all()
        if not rows:
            return None
        runner_ids = sorted({row.runner_id for row in rows})
        if len(runner_ids) > 1:
            raise RuntimeError(
                f"lease (chunk_id={chunk_id!r}, node_id={node_id!r}, epoch={epoch}) has segments "
                f"from multiple runners {runner_ids!r} — the fencing-epoch invariant this query "
                "depends on was violated"
            )
        return runner_ids[0]

    def records_for_lease(self, chunk_id: str, node_id: str, epoch: int, runner_id: str) -> list[SegmentRecordContent]:
        with self._store.read("records_for_lease") as conn:
            rows = conn.execute(records_for_lease_stmt(self._store, chunk_id, node_id, epoch, runner_id)).all()
        return [
            SegmentRecordContent(
                turn_range_start=row.turn_range_start,
                turn_range_end=row.turn_range_end,
                final=row.final,
                rejected=row.rejected,
                record_truncated=bool(row.record_truncated),  # NULL (pre-column row) reads as False
                turns_json=self._decompress(row.content, row.codec) if row.content is not None else "[]",
            )
            for row in rows
        ]

    def high_water(self, runner_id: str, *, transaction: Transaction | None = None) -> int:
        with connection_in(self._store, transaction, "high_water") as conn:
            row = conn.execute(high_water_stmt(self._store, runner_id)).one_or_none()
            return row.seq if row is not None else 0

    def natural_key_state(
        self, segment_id: str, turn_range_start: int, *, transaction: Transaction | None = None
    ) -> NaturalKeyState:
        with connection_in(self._store, transaction, "natural_key_state") as conn:
            row = conn.execute(natural_key_state_stmt(self._store, segment_id, turn_range_start)).one_or_none()
        if row is None:
            return "absent"
        return "rejected" if row.rejected else "accepted"

    def epoch_owner(self, chunk_id: str, epoch: int) -> EpochOwner | None:
        return self.epoch_owners([(chunk_id, epoch)]).get((chunk_id, epoch))

    def epoch_owners(
        self, leases: Sequence[tuple[str, int]], *, transaction: Transaction | None = None
    ) -> dict[tuple[str, int], EpochOwner]:
        wanted = set(leases)
        if not wanted:
            return {}
        epochs_by_chunk: dict[str, set[int]] = {}
        for chunk_id, epoch in wanted:
            epochs_by_chunk.setdefault(chunk_id, set()).add(epoch)
        owners: dict[tuple[str, int], EpochOwner] = {}
        with connection_in(self._store, transaction, "epoch_owners") as conn:
            # Batched by chunk id, each batch narrowed by its epochs; a pair outside
            # ``wanted`` is filtered out below.
            for batch in id_batches(sorted(epochs_by_chunk)):
                epochs = sorted(set[int]().union(*(epochs_by_chunk[c] for c in batch)))
                rows = conn.execute(epoch_owners_stmt(self._store, batch, epochs)).all()
                for row in rows:
                    if (row.chunk_id, row.epoch) in wanted:
                        owner = EpochOwner.hub() if row.runner_id is None else EpochOwner.runner(row.runner_id)
                        owners[(row.chunk_id, row.epoch)] = owner
        return owners

    def chunk_stored_bytes(self, chunk_id: str, *, transaction: Transaction | None = None) -> int:
        with connection_in(self._store, transaction, "chunk_stored_bytes") as conn:
            total = conn.execute(chunk_stored_bytes_stmt(self._store, chunk_id)).scalar_one()
            return int(total)

    def runner_window_bytes(self, runner_id: str, *, since: datetime, transaction: Transaction | None = None) -> int:
        with connection_in(self._store, transaction, "runner_window_bytes") as conn:
            total = conn.execute(runner_window_bytes_stmt(self._store, runner_id, since)).scalar_one()
            return int(total)

    # --- writes -----------------------------------------------------------------

    def set_high_water(self, runner_id: str, *, seq: int, at: datetime, transaction: LockedTransaction) -> None:
        conn = connection_for(self._store, transaction, key=transcript_lane_lock(runner_id))
        existing = conn.execute(high_water_owner_stmt(self._store, runner_id)).one_or_none()
        if existing is None:
            conn.execute(insert_high_water_stmt(self._store, runner_id, seq=seq, at=at))
            return
        conn.execute(update_high_water_stmt(self._store, runner_id, seq=seq, at=at))

    def encode_turns(self, record: TranscriptSlice) -> EncodedTurns:
        return _StoredTurns(codec=_CODEC, content=self._compress(record.turns_json, _CODEC))

    def insert_accepted(
        self,
        record: TranscriptSlice,
        *,
        turns: EncodedTurns,
        byte_count: int,
        at: datetime,
        transaction: LockedTransaction,
    ) -> None:
        stored = _stored_turns(turns)
        self._record_connection(transaction, record).execute(
            insert_accepted_stmt(
                self._store, record, byte_count=byte_count, codec=stored.codec, content=stored.content, at=at
            )
        )

    def insert_rejected(
        self, record: TranscriptSlice, *, byte_count: int, reason: str, at: datetime, transaction: LockedTransaction
    ) -> None:
        self._record_connection(transaction, record).execute(
            insert_rejected_stmt(self._store, record, byte_count=byte_count, reason=reason, at=at)
        )

    def update_to_accepted(
        self,
        record: TranscriptSlice,
        *,
        turns: EncodedTurns,
        byte_count: int,
        at: datetime,
        transaction: LockedTransaction,
    ) -> None:
        stored = _stored_turns(turns)
        self._record_connection(transaction, record).execute(
            update_to_accepted_stmt(
                self._store, record, byte_count=byte_count, codec=stored.codec, content=stored.content, at=at
            )
        )

    def update_still_rejected(
        self, record: TranscriptSlice, *, byte_count: int, reason: str, at: datetime, transaction: LockedTransaction
    ) -> None:
        self._record_connection(transaction, record).execute(
            update_still_rejected_stmt(self._store, record, byte_count=byte_count, reason=reason, at=at)
        )

    def _record_connection(self, transaction: LockedTransaction, record: TranscriptSlice) -> Connection:
        """``transaction``'s connection, refused unless it locks ``record``'s chunk and its runner's lane —
        the guards every cap sum and natural key it writes into are read under."""
        connection_for(self._store, transaction, key=transcript_lane_lock(record.runner_id))
        return connection_for(self._store, transaction, key=transcript_chunk_lock(record.chunk_id))

    # --- helpers ------------------------------------------------------------

    @staticmethod
    def _compress(turns_json: str, codec: str) -> bytes:
        assert codec == _CODEC, codec  # the store's only codec today
        return zlib.compress(turns_json.encode("utf-8"))

    @staticmethod
    def _decompress(content: bytes, codec: str | None) -> str:
        assert codec == _CODEC, codec  # the store's only codec today
        return zlib.decompress(content).decode("utf-8")

    @staticmethod
    def _index_row(segment_id: str, rows: list[Row[Any]]) -> SegmentSummary:
        return SegmentSummary(
            segment_id=segment_id,
            node_id=rows[0].node_id,
            epoch=rows[0].epoch,
            spawn_generation=rows[0].spawn_generation,
            turn_range_start=min(r.turn_range_start for r in rows),
            turn_range_end=max(r.turn_range_end for r in rows),
            final=any(r.final for r in rows),
            truncated=any(lost_turns(rejected=r.rejected, record_truncated=r.record_truncated) for r in rows),
            byte_count=sum(r.byte_count for r in rows),
            harness_id=rows[0].harness_id,
            normalizer_version=rows[0].normalizer_version,
            harness_version=rows[0].harness_version,
            received_at=max(r.received_at for r in rows),
        )


_transcript_segment_store_conforms: type[IWriteTranscriptSegments] = TranscriptSegmentStore
