"""SQLAlchemy adapter for the run-context repository seam (package-private).
All ``sqlalchemy`` usage is confined here
(``bzh:dependency-inversion``). Resolves a chunk's first work ref against
``work_items`` (``bzh:repository-split``). A run names its scope by
``scope_id``, written from and read back as the slug within the run's project."""

from __future__ import annotations

from sqlalchemy.engine import Connection

from winter_fleet.hub.domain.chunk.model import Chunk, ErrandMark
from winter_fleet.hub.domain.garden.run_context import IWriteRunContextRepository, RunContext
from winter_fleet.hub.domain.kernel.transactions import Transaction
from winter_fleet.hub.store import schema as s

# Resolves scope ids on the caller's connection.
# ast-grep-ignore: bzh:hub-store-adapter-imports
from winter_fleet.hub.store.internal.scope_store import scope_id_of
from winter_fleet.hub.store.scoped import ScopedConnections, statements_of
from winter_fleet.hub.store.transactions import connection_in


def insert_run_context_row(conn: Connection, work_item_id: str, context: RunContext) -> None:
    """Writes one ``work_item_runs`` row, on the caller's connection, inside the caller's transaction."""
    stmts = statements_of(conn)
    conn.execute(
        stmts.insert(s.work_item_runs).values(
            work_item_id=work_item_id,
            project_id=context.project_id,
            routine_name=context.routine_name,
            scope_id=scope_id_of(stmts, context.scope_slug, context.project_id),
            mode=context.mode,
            cadence_id=context.errand.cadence_id if context.errand is not None else None,
            chore_id=context.errand.chore_id if context.errand is not None else None,
        )
    )


class RunContextStore:
    """Read-write run-context adapter over the hub store engine."""

    def __init__(self, store: ScopedConnections) -> None:
        self._store = store

    def for_chunk(self, chunk: Chunk) -> RunContext | None:
        pointer = chunk.originating_ref()
        if pointer is None:
            return None
        with self._store.read("for_chunk") as conn:
            item_row = conn.execute(
                self._store.select(s.work_items, s.work_items.c.work_item_id).where(
                    s.work_items.c.source == pointer.source, s.work_items.c.ref == pointer.ref
                )
            ).one_or_none()
            if item_row is None:
                return None
            runs = self._store.scope_join(
                s.work_item_runs, s.scopes, s.work_item_runs.c.scope_id == s.scopes.c.scope_id
            )
            row = conn.execute(
                self._store.select(
                    runs,
                    s.work_item_runs.c.routine_name,
                    s.scopes.c.slug.label("scope_slug"),
                    s.work_item_runs.c.mode,
                    s.work_item_runs.c.project_id,
                    s.work_item_runs.c.cadence_id,
                    s.work_item_runs.c.chore_id,
                ).where(s.work_item_runs.c.work_item_id == item_row.work_item_id)
            ).one_or_none()
        if row is None:
            return None
        return RunContext(
            routine_name=row.routine_name,
            scope_slug=row.scope_slug,
            mode=row.mode,
            project_id=row.project_id,
            errand=(
                ErrandMark(cadence_id=row.cadence_id, chore_id=row.chore_id)
                if row.cadence_id is not None and row.chore_id is not None
                else None
            ),
        )

    def record(self, work_item_id: str, context: RunContext, *, transaction: Transaction | None = None) -> None:
        with connection_in(self._store, transaction, "record", write=True) as conn:
            insert_run_context_row(conn, work_item_id, context)


_run_context_store_conforms: type[IWriteRunContextRepository] = RunContextStore
