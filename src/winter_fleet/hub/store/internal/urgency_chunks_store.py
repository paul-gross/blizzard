"""SQLAlchemy adapter for the open chunks carrying an urgency (package-private).

A chunk carries its urgency in ``chunks.urgency_id``, read through the tenant-led ``ix_chunks_tenant_urgency_id``. Open
means non-terminal by the status the chunk's facts derive, as the chunk store derives live statuses: the
:func:`maybe_live` prefilter narrows the candidates, ephemeral chunks drop with it, and a candidate with no terminal
transition is open without loading a fact, so it is counted in SQL. Only a candidate with one is loaded, and the status
families' facts settle it. A move rewrites the column in place and touches nothing else of the chunk, refusing only a
chunk no longer carrying the urgency it was read under; a finished chunk keeps its urgency because the caller holds the
chunk rows' lock across its read and the move, and every write that finishes a chunk takes that lock."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence

from sqlalchemy import ColumnElement, func
from sqlalchemy.engine import Connection

from winter_fleet.foundation.chunk_status import TERMINAL_STATUSES
from winter_fleet.foundation.store.batching import id_batches
from winter_fleet.hub.domain.kernel.transactions import Transaction
from winter_fleet.hub.domain.urgency.model import UrgencyId
from winter_fleet.hub.domain.urgency.ports import IWriteUrgencyChunks
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal.chunk_fact_loading import STATUS_FAMILIES, load_chunk_facts
from winter_fleet.hub.store.internal.chunk_rows import ephemeral_ids_select
from winter_fleet.hub.store.internal.chunk_terminal_predicates import has_terminal_transition, maybe_live
from winter_fleet.hub.store.scoped import ScopedConnections, ScopedStatements, statements_of
from winter_fleet.hub.store.transactions import connection_in


def _candidates(stmts: ScopedStatements) -> list[ColumnElement[bool]]:
    """The chunks that may be open: :func:`maybe_live` and not ephemeral."""
    return [maybe_live(stmts), s.chunks.c.chunk_id.not_in(ephemeral_ids_select(stmts))]


def _residue_holders(conn: Connection, urgency_ids: Sequence[str]) -> dict[str, str]:
    """Each candidate carrying one of ``urgency_ids`` with a terminal transition — the residue SQL cannot settle —
    that derives non-terminal, mapped to the urgency it carries."""
    stmts = statements_of(conn)
    residue: dict[str, str] = {}
    for batch in id_batches(sorted(set(urgency_ids))):
        rows = conn.execute(
            stmts.select(s.chunks, s.chunks.c.chunk_id, s.chunks.c.urgency_id).where(
                s.chunks.c.urgency_id.in_(batch), *_candidates(stmts), has_terminal_transition(stmts)
            )
        ).all()
        residue.update((row.chunk_id, row.urgency_id) for row in rows)
    if not residue:
        return {}
    facts = load_chunk_facts(conn, sorted(residue), families=STATUS_FAMILIES)
    return {chunk_id: residue[chunk_id] for chunk_id, held in facts.items() if held.status() not in TERMINAL_STATUSES}


def _settled_open_counts(conn: Connection, urgency_ids: Sequence[str]) -> Counter[str]:
    """How many candidates per urgency have no terminal transition — open without loading a fact."""
    stmts = statements_of(conn)
    counted: Counter[str] = Counter()
    for batch in id_batches(sorted(set(urgency_ids))):
        rows = (
            conn.execute(
                stmts.select(s.chunks, s.chunks.c.urgency_id, func.count())
                .where(s.chunks.c.urgency_id.in_(batch), *_candidates(stmts), ~has_terminal_transition(stmts))
                .group_by(s.chunks.c.urgency_id)
            )
            .tuples()
            .all()
        )
        counted.update(dict(rows))
    return counted


def _settled_open_ids(conn: Connection, urgency_id: str) -> list[str]:
    """The ids of ``urgency_id``'s candidates with no terminal transition — open without loading a fact, the retire
    path's share of :func:`open_chunks`."""
    stmts = statements_of(conn)
    return list(
        conn.execute(
            stmts.select(s.chunks, s.chunks.c.chunk_id).where(
                s.chunks.c.urgency_id == urgency_id, *_candidates(stmts), ~has_terminal_transition(stmts)
            )
        ).scalars()
    )


class UrgencyChunksStore:
    """Counts and moves the open chunks carrying an urgency."""

    def __init__(self, store: ScopedConnections) -> None:
        self._store = store

    def open_counts(self, urgency_ids: Sequence[UrgencyId]) -> dict[UrgencyId, int]:
        with self._store.read("urgency_open_counts") as conn:
            counted = _settled_open_counts(conn, urgency_ids)
            counted.update(_residue_holders(conn, urgency_ids).values())
        return {urgency_id: counted.get(urgency_id, 0) for urgency_id in urgency_ids}

    def open_chunks(self, urgency_id: UrgencyId, *, transaction: Transaction | None = None) -> list[str]:
        with connection_in(self._store, transaction, "urgency_open_chunks") as conn:
            return sorted({*_settled_open_ids(conn, urgency_id), *_residue_holders(conn, [urgency_id])})

    def move(
        self,
        chunk_ids: Sequence[str],
        *,
        from_id: UrgencyId,
        to: UrgencyId,
        transaction: Transaction | None = None,
    ) -> list[str]:
        if not chunk_ids:
            return []
        moved: list[str] = []
        with connection_in(self._store, transaction, "move_urgency_chunks", write=True) as conn:
            stmts = statements_of(conn)
            for batch in id_batches(sorted(set(chunk_ids))):
                moved.extend(
                    conn.execute(
                        stmts.update(s.chunks)
                        .where(s.chunks.c.chunk_id.in_(batch), s.chunks.c.urgency_id == from_id)
                        .values(urgency_id=to)
                        .returning(s.chunks.c.chunk_id)
                    ).scalars()
                )
        return sorted(moved)


_urgency_chunks_store_conforms: type[IWriteUrgencyChunks] = UrgencyChunksStore
