"""SQLAlchemy adapter for the chunk record seam (package-private).

All ``sqlalchemy`` usage is confined here (``bzh:dependency-inversion``). Facts only
(``bzh:facts-not-status``): every write appends a row or repins a column the domain
already resolved; nothing here derives status. Timestamps arrive already stamped
(``bzh:injected-clock``)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, Connection, FromClause, Select, and_, or_, union_all

from blizzard.foundation.chunk_status import ChunkStatus
from blizzard.foundation.clock import IClock
from blizzard.foundation.instants import as_utc, iso_utc
from blizzard.foundation.node_steps import Executor
from blizzard.foundation.store.batching import id_batches
from blizzard.hub.domain.chunk.model import Chunk, IntendedMigration, WorkRef
from blizzard.hub.domain.chunk.ports.queue import QueueList
from blizzard.hub.domain.chunk.ports.record import ChunkPage, IWriteChunkRecordRepository, QueueKey
from blizzard.hub.domain.chunk.ports.work_refs import work_ref_lock
from blizzard.hub.domain.kernel.pagination import MalformedCursor, decode_cursor, encode_cursor
from blizzard.hub.domain.kernel.transactions import LockedTransaction, ReadTransaction, Transaction
from blizzard.hub.domain.projects.model import ProjectId
from blizzard.hub.domain.urgency.model import UrgencyId
from blizzard.hub.store import schema as s
from blizzard.hub.store.internal.chunk_rows import (
    DEFAULT_HARNESSES,
    DEFAULT_MODEL,
    INTENDED_MIGRATION,
    chunk_row,
    ephemeral_ids,
    ephemeral_ids_in,
    ephemeral_ids_select,
    graph_id_of_batch,
    insert_chunk_rows,
    is_ephemeral_id,
    record_deleted_row,
)
from blizzard.hub.store.internal.chunk_terminal_predicates import (
    done_completed_at,
    finishing_completion,
    finishing_transition,
    maybe_live,
    settled_done,
)
from blizzard.hub.store.internal.fact_families import ephemeral_tables
from blizzard.hub.store.scoped import ScopedConnections, ScopedStatements
from blizzard.hub.store.transactions import connection_for, connection_in

#: `(minted_at, chunk_id)` — the tiebreak `minted_at desc` alone lacks.
_CURSOR_ARITY = 2

#: The most chunks a project may hold for ``newest_done`` to rank it from its chunks. At or below it, deriving each
#: chunk's finish instant is cheaper than walking a long finish history for rows the project may not have.
_PROJECT_RANKED_FROM_CHUNKS = 100

#: The status each list's members stand at (``bzh:ranking-is-per-list``).
_LIST_STATUS = {QueueList.READY: ChunkStatus.READY, QueueList.NOT_READY: ChunkStatus.NOT_READY}


def _encode_chunk_cursor(chunk: Chunk) -> str:
    return encode_cursor(iso_utc(chunk.minted_at), chunk.chunk_id)


def _decode_chunk_cursor(cursor: str) -> tuple[datetime, str]:
    parts = decode_cursor(cursor)
    if len(parts) != _CURSOR_ARITY or not isinstance(parts[0], str) or not isinstance(parts[1], str):
        raise MalformedCursor(cursor)
    try:
        minted_at = as_utc(datetime.fromisoformat(parts[0]))
    except ValueError:
        raise MalformedCursor(cursor) from None
    return minted_at, parts[1]


def _newest_finished_arm(
    stmts: ScopedStatements,
    facts: FromClause,
    finished_at: ColumnElement[datetime],
    finishing: Sequence[ColumnElement[bool]],
    limit: int,
    project: ProjectId | None,
) -> Select[Any]:
    """One arm of ``newest_done``: ``(chunk_id, finished_at)`` of the newest ``limit`` rows of ``facts`` that meet
    ``finishing``. Every exclusion sits ahead of the ``LIMIT``, so an excluded candidate never shortens the arm."""
    chunk_id = facts.c.chunk_id
    criteria: list[ColumnElement[bool]] = []
    if project is not None:
        # First: SQLite runs these tests in written order, and a project holding few done chunks makes the
        # arm walk the tenant's whole finish history.
        criteria.append(stmts.exists(s.chunks, s.chunks.c.chunk_id == chunk_id, s.chunks.c.project_id == project))
    criteria.extend(finishing)
    criteria.extend(~stmts.exists(table, table.c.chunk_id == chunk_id) for table in ephemeral_tables())
    newest = (
        stmts.select(facts, chunk_id.label("chunk_id"), finished_at.label("finished_at"))
        .where(*criteria)
        .order_by(finished_at.desc(), chunk_id.desc())
        .limit(limit)
        .subquery()
    )
    # Wrapped: SQLite takes no ``ORDER BY`` or ``LIMIT`` on a compound select's own member.
    return stmts.select(newest, newest.c.chunk_id, newest.c.finished_at)


def _newest_finished_stmt(stmts: ScopedStatements, limit: int, project: ProjectId | None) -> Select[Any]:
    """``newest_done`` from the finishing facts: one statement merging two arms, each reading its facts newest first
    and stopping at ``limit`` rows — terminal transitions (:func:`finishing_transition`) and operator completions
    (:func:`finishing_completion`)."""
    terminal = s.transitions.alias("terminal_transition")
    completion = s.chunk_completed.alias("ranked_completion")
    arms = union_all(
        _newest_finished_arm(
            stmts, terminal, terminal.c.recorded_at, finishing_transition(stmts, terminal), limit, project
        ),
        _newest_finished_arm(
            stmts, completion, completion.c.completed_at, finishing_completion(stmts, completion), limit, project
        ),
    ).subquery("newest_finished")
    stmt = stmts.select(arms, arms.c.chunk_id)
    return stmt.order_by(arms.c.finished_at.desc(), arms.c.chunk_id.desc()).limit(limit)


def _newest_of_project_stmt(stmts: ScopedStatements, project: ProjectId, limit: int) -> Select[Any]:
    """``newest_done`` from ``project``'s own chunks, deriving each one's finish instant: its cost follows how many
    chunks the project holds."""
    stmt = stmts.select(s.chunks, s.chunks.c.chunk_id).where(s.chunks.c.project_id == project, settled_done(stmts))
    for table in ephemeral_tables():
        stmt = stmt.where(~stmts.exists(table, table.c.chunk_id == s.chunks.c.chunk_id))
    return stmt.order_by(done_completed_at(stmts).desc(), s.chunks.c.chunk_id.desc()).limit(limit)


def _chunk_page_stmt(
    stmts: ScopedStatements,
    after: tuple[datetime, str] | None,
    limit: int,
    done_since: datetime | None,
    done_kept: Collection[str],
    project: ProjectId | None,
) -> Select[Any]:
    stmt = stmts.select(s.chunks)
    # Grouped-away and deleted chunks are gone from every read: excluded here so a page never reads past them.
    for table in ephemeral_tables():
        stmt = stmt.where(~stmts.exists(table, table.c.chunk_id == s.chunks.c.chunk_id))
    if project is not None:
        stmt = stmt.where(s.chunks.c.project_id == project)
    if done_since is not None:
        outside_window = ~settled_done(stmts, finished_before=done_since)
        stmt = stmt.where(
            or_(outside_window, s.chunks.c.chunk_id.in_(list(done_kept))) if done_kept else outside_window
        )
    if after is not None:
        minted_at, chunk_id = after
        c = s.chunks.c
        # The portable spelling of `(minted_at, chunk_id) < (minted_at, chunk_id)` —
        # row-value comparison support varies by backend (`bzh:sql-portable`).
        stmt = stmt.where(or_(c.minted_at < minted_at, and_(c.minted_at == minted_at, c.chunk_id < chunk_id)))
    return stmt.order_by(s.chunks.c.minted_at.desc(), s.chunks.c.chunk_id.desc()).limit(limit)


def _named_with_status(status: ChunkStatus, statuses: Mapping[str, ChunkStatus]) -> list[str]:
    return [chunk_id for chunk_id, derived in statuses.items() if derived is status]


class ChunkRecordStore:
    """The chunk row itself — mint, listing, and the repin columns."""

    def __init__(self, store: ScopedConnections, clock: IClock) -> None:
        self._store = store
        self._clock = clock

    def record_deleted(self, chunk_id: str, *, by: str, at: datetime, transaction: LockedTransaction) -> int:
        return record_deleted_row(connection_for(self._store, transaction, chunk=chunk_id), chunk_id, by=by, at=at)

    def set_urgency(self, chunk_id: str, *, urgency_id: UrgencyId, transaction: LockedTransaction) -> None:
        connection_for(self._store, transaction, chunk=chunk_id).execute(
            self._store.update(s.chunks).where(s.chunks.c.chunk_id == chunk_id).values(urgency_id=urgency_id)
        )

    def get(self, chunk_id: str, *, transaction: ReadTransaction | None = None) -> Chunk | None:
        connection = connection_in(self._store, transaction, "get")
        with connection as conn:
            row = conn.execute(self._store.select(s.chunks).where(s.chunks.c.chunk_id == chunk_id)).one_or_none()
            if row is None or is_ephemeral_id(conn, chunk_id):
                return None  # a grouped-away or deleted chunk is ephemeral — gone from every read
            return chunk_row(conn, row)

    def exists(self, chunk_id: str) -> bool:
        with self._store.read("exists") as conn:
            query = (
                self._store.select(s.chunks, s.chunks.c.chunk_id)
                .where(s.chunks.c.chunk_id == chunk_id)
                .where(s.chunks.c.chunk_id.not_in(ephemeral_ids_select(self._store)))
            )
            return conn.execute(query).first() is not None

    def get_many(self, chunk_ids: Sequence[str], *, transaction: ReadTransaction | None = None) -> dict[str, Chunk]:
        """`src/blizzard/hub/domain/chunk/ports/record.py`'s `IReadChunkRecordRepository.get_many`.

        Reads each batch's full ``chunks`` rows once, via :func:`ephemeral_ids_in`."""
        if not chunk_ids:
            return {}
        with connection_in(self._store, transaction, "get_many") as conn:
            result: dict[str, Chunk] = {}
            for batch in id_batches(chunk_ids):
                rows = {
                    r.chunk_id: r
                    for r in conn.execute(self._store.select(s.chunks).where(s.chunks.c.chunk_id.in_(batch))).all()
                }
                if not rows:
                    continue
                ephemeral = ephemeral_ids_in(conn, batch)
                surviving = [chunk_id for chunk_id in rows if chunk_id not in ephemeral]
                pointers: dict[str, list[WorkRef]] = defaultdict(list)
                for p in conn.execute(
                    self._store.select(s.chunk_work_refs)
                    .where(s.chunk_work_refs.c.chunk_id.in_(surviving))
                    .order_by(s.chunk_work_refs.c.id)
                ).all():
                    pointers[p.chunk_id].append(WorkRef(source=p.source, ref=p.ref))
                for chunk_id in surviving:
                    r = rows[chunk_id]
                    result[chunk_id] = Chunk(
                        chunk_id=r.chunk_id,
                        graph_id=r.graph_id,
                        work_refs=pointers[r.chunk_id],
                        minted_at=r.minted_at,
                        default_model=DEFAULT_MODEL.decode(r.default_model),
                        default_effort=r.default_effort,
                        default_harnesses=DEFAULT_HARNESSES.decode(r.default_harnesses),
                        intended_migration=INTENDED_MIGRATION.decode(r.intended_migration),
                        project_id=r.project_id,
                        urgency_id=r.urgency_id,
                    )
            return result

    def graph_id_of_many(self, chunk_ids: Sequence[str]) -> dict[str, str]:
        """`get_many`'s narrow sibling — just the chunk_id -> graph_id pins, ephemeral
        ids excluded, without either table's row read `get_many` also pays for."""
        if not chunk_ids:
            return {}
        result: dict[str, str] = {}
        with self._store.read("graph_id_of_many") as conn:
            for batch in id_batches(chunk_ids):
                result.update(graph_id_of_batch(conn, batch))
        return result

    def list_all(self) -> list[Chunk]:
        """Every non-ephemeral chunk, newest-minted first. Reads ``chunk_work_refs`` with
        one bulk query grouped by chunk id in Python rather than a per-chunk
        query, so the read stays bounded regardless of fleet size."""
        with self._store.read("list_all") as conn:
            ephemeral = ephemeral_ids(conn)
            rows = [
                r
                for r in conn.execute(self._store.select(s.chunks).order_by(s.chunks.c.minted_at.desc())).all()
                if r.chunk_id not in ephemeral  # a grouped-away or deleted chunk is removed from every listing
            ]
            pointers: dict[str, list[WorkRef]] = defaultdict(list)
            for p in conn.execute(self._store.select(s.chunk_work_refs).order_by(s.chunk_work_refs.c.id)).all():
                pointers[p.chunk_id].append(WorkRef(source=p.source, ref=p.ref))
            return [
                Chunk(
                    chunk_id=r.chunk_id,
                    graph_id=r.graph_id,
                    work_refs=pointers[r.chunk_id],
                    minted_at=r.minted_at,
                    default_model=DEFAULT_MODEL.decode(r.default_model),
                    default_effort=r.default_effort,
                    default_harnesses=DEFAULT_HARNESSES.decode(r.default_harnesses),
                    intended_migration=INTENDED_MIGRATION.decode(r.intended_migration),
                    project_id=r.project_id,
                    urgency_id=r.urgency_id,
                )
                for r in rows
            ]

    def pinned_to_actionless_hub_nodes(self) -> list[str]:
        nodes = s.graph_nodes
        actionless = self._store.exists(
            nodes,
            nodes.c.graph_id == s.chunks.c.graph_id,
            nodes.c.executor == Executor.HUB.value,
            nodes.c.action.is_(None),
        )
        stmt = self._store.select(s.chunks, s.chunks.c.chunk_id).where(actionless, maybe_live(self._store))
        for table in ephemeral_tables():
            stmt = stmt.where(~self._store.exists(table, table.c.chunk_id == s.chunks.c.chunk_id))
        with self._store.read("pinned_to_actionless_hub_nodes") as conn:
            return [r.chunk_id for r in conn.execute(stmt.order_by(s.chunks.c.chunk_id)).all()]

    def newest_done(self, *, limit: int, project: ProjectId | None = None) -> list[str]:
        """The ids of the ``limit`` most recently finished ``done`` chunks, newest first, ``chunk_id``
        breaking a same-instant tie, ephemeral chunks excluded. ``project`` narrows to that project's chunks.

        Ranked from the finishing facts (:func:`_newest_finished_stmt`), whose cost follows ``limit``. A project
        holding fewer than ``limit`` of them never fills it, and no index orders them by project, so a project
        of at most :data:`_PROJECT_RANKED_FROM_CHUNKS` chunks is ranked from its own chunks instead
        (:func:`_newest_of_project_stmt`) — one more statement to count them, and the same answer either way."""
        if limit < 1:
            raise ValueError(f"limit must be at least 1, got {limit}")
        with self._store.read("newest_done") as conn:
            if project is not None and self._holds_at_most(conn, project, _PROJECT_RANKED_FROM_CHUNKS):
                stmt = _newest_of_project_stmt(self._store, project, limit)
            else:
                stmt = _newest_finished_stmt(self._store, limit, project)
            return [r.chunk_id for r in conn.execute(stmt).all()]

    def _holds_at_most(self, conn: Connection, project: ProjectId, count: int) -> bool:
        """Whether ``project`` holds ``count`` chunks or fewer, reading at most one past it."""
        stmt = self._store.select(s.chunks, s.chunks.c.chunk_id).where(s.chunks.c.project_id == project)
        return len(conn.execute(stmt.limit(count + 1)).all()) <= count

    def list_page(
        self,
        *,
        cursor: str | None = None,
        limit: int,
        done_since: datetime | None = None,
        done_kept: Collection[str] = (),
        project: ProjectId | None = None,
    ) -> ChunkPage:
        """`list_all`'s bounded sibling: one SQL keyset window of `limit + 1` rows, grouped-away and deleted
        chunks excluded in the statement itself (:func:`_chunk_page_stmt`), so a `next_cursor` walk sees every
        visible chunk exactly once; ``done_since`` narrows it in SQL (:func:`settled_done`) except
        for the ``done_kept`` ids, and ``project`` to that project's chunks."""
        if limit < 1:
            raise ValueError(f"limit must be at least 1, got {limit}")
        after = _decode_chunk_cursor(cursor) if cursor is not None else None
        with self._store.read("list_page") as conn:
            rows = conn.execute(_chunk_page_stmt(self._store, after, limit + 1, done_since, done_kept, project)).all()
            page_rows = rows[:limit]
            pointers: dict[str, list[WorkRef]] = defaultdict(list)
            for batch in id_batches([r.chunk_id for r in page_rows]):
                for p in conn.execute(
                    self._store.select(s.chunk_work_refs)
                    .where(s.chunk_work_refs.c.chunk_id.in_(batch))
                    .order_by(s.chunk_work_refs.c.id)
                ).all():
                    pointers[p.chunk_id].append(WorkRef(source=p.source, ref=p.ref))
        chunks = [
            Chunk(
                chunk_id=r.chunk_id,
                graph_id=r.graph_id,
                work_refs=pointers[r.chunk_id],
                minted_at=r.minted_at,
                default_model=DEFAULT_MODEL.decode(r.default_model),
                default_effort=r.default_effort,
                default_harnesses=DEFAULT_HARNESSES.decode(r.default_harnesses),
                intended_migration=INTENDED_MIGRATION.decode(r.intended_migration),
                project_id=r.project_id,
                urgency_id=r.urgency_id,
            )
            for r in page_rows
        ]
        next_cursor = _encode_chunk_cursor(chunks[-1]) if len(rows) > limit and chunks else None
        return ChunkPage(chunks=chunks, next_cursor=next_cursor)

    def queue_keys(self, list_: QueueList, *, statuses: Mapping[str, ChunkStatus]) -> list[QueueKey]:
        """Excludes ephemeral ids by an uncorrelated ``NOT IN``, for the reason pinned in
        ``tests/component/hub/store/internal/test_chunk_record_store_bulk_reads.py``'s
        ``test_queue_keys_reads_the_ephemeral_set_once_per_statement_not_once_per_member``."""
        named = _named_with_status(_LIST_STATUS[list_], statuses)
        if not named:
            return []
        c = s.chunks.c
        stmt = self._store.select(s.chunks, c.chunk_id, c.project_id, c.minted_at).where(
            c.chunk_id.not_in(ephemeral_ids_select(self._store))
        )
        with self._store.read("queue_keys") as conn:
            return [
                QueueKey(chunk_id=r.chunk_id, project_id=r.project_id, minted_at=r.minted_at)
                for batch in id_batches(named)
                for r in conn.execute(stmt.where(c.chunk_id.in_(batch))).all()
            ]

    def list_ready(self, *, statuses: Mapping[str, ChunkStatus], transaction: Transaction | None = None) -> list[Chunk]:
        return self._listed_with_status(ChunkStatus.READY, statuses=statuses, transaction=transaction)

    def list_not_ready(
        self, *, statuses: Mapping[str, ChunkStatus], transaction: Transaction | None = None
    ) -> list[Chunk]:
        return self._listed_with_status(ChunkStatus.NOT_READY, statuses=statuses, transaction=transaction)

    def _listed_with_status(
        self, status: ChunkStatus, *, statuses: Mapping[str, ChunkStatus], transaction: Transaction | None
    ) -> list[Chunk]:
        """The chunks ``statuses`` — the caller's own already-derived live fleet statuses,
        never this seam's own facts read — names at ``status``, reconstituted by id
        (``bzh:bulk-reconstitution``) so the read is bounded by the live set. An id deleted
        since the caller derived ``statuses`` is silently dropped by :meth:`get_many`."""
        named = _named_with_status(status, statuses)
        return list(self.get_many(named, transaction=transaction).values())

    def mint(self, chunk: Chunk, *, transaction: LockedTransaction) -> None:
        conn = connection_for(self._store, transaction)
        for pointer in chunk.work_refs:
            connection_for(self._store, transaction, key=work_ref_lock(pointer))
        insert_chunk_rows(conn, chunk)

    def set_graph(self, chunk_id: str, *, graph_id: str, transaction: LockedTransaction) -> None:
        self._set_graph_conn(connection_for(self._store, transaction, chunk=chunk_id), chunk_id, graph_id=graph_id)

    def _set_graph_conn(self, conn: Connection, chunk_id: str, *, graph_id: str) -> None:
        conn.execute(self._store.update(s.chunks).where(s.chunks.c.chunk_id == chunk_id).values(graph_id=graph_id))

    def set_defaults(
        self,
        chunk_id: str,
        *,
        default_model: list[str],
        default_effort: str | None,
        default_harnesses: list[str],
        transaction: LockedTransaction,
    ) -> None:
        self._set_defaults_conn(
            connection_for(self._store, transaction, chunk=chunk_id),
            chunk_id,
            default_model=default_model,
            default_effort=default_effort,
            default_harnesses=default_harnesses,
        )

    def _set_defaults_conn(
        self,
        conn: Connection,
        chunk_id: str,
        *,
        default_model: list[str],
        default_effort: str | None,
        default_harnesses: list[str],
    ) -> None:
        conn.execute(
            self._store.update(s.chunks)
            .where(s.chunks.c.chunk_id == chunk_id)
            .values(
                default_model=DEFAULT_MODEL.encode(default_model),
                default_effort=default_effort,
                default_harnesses=DEFAULT_HARNESSES.encode(default_harnesses),
            )
        )

    def set_intended_migration(
        self, chunk_id: str, *, intended: IntendedMigration | None, transaction: LockedTransaction
    ) -> None:
        self._set_intended_migration_conn(
            connection_for(self._store, transaction, chunk=chunk_id), chunk_id, intended=intended
        )

    def _set_intended_migration_conn(
        self, conn: Connection, chunk_id: str, *, intended: IntendedMigration | None
    ) -> None:
        conn.execute(
            self._store.update(s.chunks)
            .where(s.chunks.c.chunk_id == chunk_id)
            .values(intended_migration=INTENDED_MIGRATION.encode(intended))
        )


_record_conforms: type[IWriteChunkRecordRepository] = ChunkRecordStore
