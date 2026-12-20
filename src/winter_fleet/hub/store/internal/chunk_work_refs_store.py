"""SQLAlchemy adapter for the chunk work-refs seam (package-private).

All ``sqlalchemy`` usage is confined here (``bzh:dependency-inversion``). Facts only
(``bzh:facts-not-status``): every write appends a row; nothing here derives status.
Timestamps arrive already stamped (``bzh:injected-clock``)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, Label, func, select

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.store.batching import id_batches
from winter_fleet.hub.domain.chunk.model import WorkRef
from winter_fleet.hub.domain.chunk.ports.work_refs import IWriteChunkWorkRefsRepository, WorkRefsSignature
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction, ReadTransaction
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal.chunk_rows import ephemeral_ids, ephemeral_ids_in
from winter_fleet.hub.store.internal.chunk_terminal_predicates import maybe_live
from winter_fleet.hub.store.internal.fact_families import ephemeral_tables, status_family_tables
from winter_fleet.hub.store.scoped import ScopedConnections, statements_of
from winter_fleet.hub.store.transactions import connection_for, connection_in


class ChunkWorkRefsStore:
    """The chunk's held work refs — the pointers back to the work item(s) it serves."""

    def __init__(self, store: ScopedConnections, clock: IClock) -> None:
        self._store = store
        self._clock = clock

    def held_work_refs(self) -> list[tuple[WorkRef, str]]:
        refs = s.chunk_work_refs
        with self._store.read("held_work_refs") as conn:
            ephemeral = ephemeral_ids(conn)
            rows = conn.execute(self._store.select(refs, refs.c.chunk_id, refs.c.source, refs.c.ref)).all()
        # A grouped-away or deleted chunk's pointer moved on or is withdrawn.
        return [
            (WorkRef(source=row.source, ref=row.ref), row.chunk_id) for row in rows if row.chunk_id not in ephemeral
        ]

    def live_work_refs_signature(self) -> WorkRefsSignature:
        """One statement of append-only aggregates over the tenant's rows of every table
        :meth:`held_work_refs` and the live statuses read: the status families' tables, ``chunk_work_refs``, and the
        registry's ephemeral tables (``fact_families.ephemeral_tables``) — a count each, plus the highest ``id``
        where the table has one."""
        tables = sorted((*status_family_tables(), s.chunk_work_refs, *ephemeral_tables()), key=lambda t: t.name)
        columns: list[Label[Any]] = []
        for table in tables:
            columns.append(self._store.select(table, func.count()).scalar_subquery().label(f"{table.name}__count"))
            if "id" in table.c:
                columns.append(
                    self._store.select(table, func.max(table.c.id)).scalar_subquery().label(f"{table.name}__max_id")
                )
        with self._store.read("live_work_refs_signature") as conn:
            row = conn.execute(select(*columns)).mappings().one()
        return WorkRefsSignature(
            marks=tuple((table.name, row[f"{table.name}__count"], row.get(f"{table.name}__max_id")) for table in tables)
        )

    def holder_candidates(
        self, pointers: Iterable[WorkRef], *, transaction: ReadTransaction | None = None
    ) -> list[tuple[WorkRef, str]]:
        pointers = list(pointers)
        if not pointers:
            return []
        with connection_in(self._store, transaction, "holder_candidates") as conn:
            return self._holder_candidates(conn, pointers)

    @staticmethod
    def _holder_candidates(conn: Connection, pointers: list[WorkRef]) -> list[tuple[WorkRef, str]]:
        """Every ``(pointer, chunk_id)`` pair naming one of ``pointers`` whose chunk is neither ephemeral nor settled
        terminal. ``chunk_work_refs`` carries no cross-source uniqueness on ``ref`` alone, so pointers are grouped by
        ``source`` first and each source's refs batched through a plain single-column ``IN``
        (``bzh:sql-portable``). The pointer set bounds every read: only chunks that held one of
        these pointers are asked about."""
        refs_by_source: dict[str, list[str]] = defaultdict(list)
        for pointer in pointers:
            refs_by_source[pointer.source].append(pointer.ref)

        stmts = statements_of(conn)
        pairs: list[tuple[WorkRef, str]] = []
        for source, refs in refs_by_source.items():
            for batch in id_batches(refs):
                rows = conn.execute(
                    stmts.select(s.chunk_work_refs, s.chunk_work_refs.c.chunk_id, s.chunk_work_refs.c.ref).where(
                        (s.chunk_work_refs.c.source == source) & (s.chunk_work_refs.c.ref.in_(batch))
                    )
                ).all()
                pairs.extend((WorkRef(source=source, ref=row.ref), row.chunk_id) for row in rows)
        held_ids = sorted({chunk_id for _, chunk_id in pairs})
        ephemeral = {chunk_id for batch in id_batches(held_ids) for chunk_id in ephemeral_ids_in(conn, batch)}
        maybe_live_ids = {
            chunk_id
            for batch in id_batches([c for c in held_ids if c not in ephemeral])
            for chunk_id in conn.execute(
                stmts.select(s.chunks, s.chunks.c.chunk_id).where(s.chunks.c.chunk_id.in_(batch), maybe_live(stmts))
            ).scalars()
        }
        return [(pointer, chunk_id) for pointer, chunk_id in pairs if chunk_id in maybe_live_ids]

    def add_work_refs(
        self, chunk_id: str, pointers: list[WorkRef], *, at: datetime, transaction: LockedTransaction
    ) -> None:
        self._add_work_refs_conn(connection_for(self._store, transaction, chunk=chunk_id), chunk_id, pointers)

    def _add_work_refs_conn(self, conn: Connection, chunk_id: str, pointers: list[WorkRef]) -> None:
        existing = {
            (p.source, p.ref)
            for p in conn.execute(
                self._store.select(s.chunk_work_refs, s.chunk_work_refs.c.source, s.chunk_work_refs.c.ref).where(
                    s.chunk_work_refs.c.chunk_id == chunk_id
                )
            ).all()
        }
        for pointer in pointers:
            if (pointer.source, pointer.ref) in existing:
                continue
            conn.execute(
                self._store.insert(s.chunk_work_refs).values(chunk_id=chunk_id, source=pointer.source, ref=pointer.ref)
            )
            existing.add((pointer.source, pointer.ref))


_work_refs_conforms: type[IWriteChunkWorkRefsRepository] = ChunkWorkRefsStore
