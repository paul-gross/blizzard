"""SQLAlchemy adapters for the runner-transfer seams (package-private): one runner's rows copied between two stores, or
removed from one.

Both stores' connections are bound to the moving runner and build every statement, so the runner statement guard judges
a transfer like any adapter's writes. The tables are the schema's runner-scoped ones in reference order; the outboxes go
through :mod:`.base`'s carry seam. The caller coordinates host rows in the same destination unit."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import Connection, CursorResult, Table, inspect

from winter_fleet.foundation.logging import get_logger
from winter_fleet.runner.store import schema
from winter_fleet.runner.store.internal.base import CARRIED_OUTBOX_TABLES, carry_outbox_rows
from winter_fleet.runner.store.internal.row_transfer import (
    WORKSPACE_COLUMN,
    in_reference_order,
    references,
    remapped,
    source_rows,
    surrogate_key,
)
from winter_fleet.runner.store.internal.transactions import connection_for, connection_in
from winter_fleet.runner.store.scoped import RUNNER_COLUMN, RUNNER_SCOPING, RunnerStoreConnections
from winter_fleet.runner.transactions import RunnerReadTransaction, RunnerTransaction
from winter_fleet.runner.transfer.rows import (
    IRunnerRowRemoval,
    IRunnerTransfer,
    RowCopy,
)

#: The area whose tables this module writes, matched against each table's ``info["owner"]``.
AREA = "transfer"

_log = get_logger("winter_fleet.runner.store")

#: Every runner-scoped table of the schema, a referred-to table before each table naming it.
_RUNNER_TABLES: tuple[Table, ...] = tuple(
    in_reference_order(t for t in schema.metadata.sorted_tables if RUNNER_SCOPING.is_keyed(t))
)

#: The runner-scoped tables some column refers to, whose issued keys a copy records.
_REFERRED = frozenset(target for t in _RUNNER_TABLES for target in references(t).values())


class RunnerTransferStore:
    # Declared bulk-transfer exception: one adapter spans all runner tables and carries the outbox.

    def __init__(self, source: RunnerStoreConnections, destination: RunnerStoreConnections) -> None:
        if source.bound_runner_id() != destination.bound_runner_id():
            raise ValueError("a transfer's two stores must be bound to the one runner it moves")
        self._source = source
        self._destination = destination

    def copy_runner_tables(
        self,
        *,
        workspace_ids: Mapping[str, str],
        bound_workspaces: Sequence[str],
        source: RunnerReadTransaction,
        transaction: RunnerTransaction,
    ) -> tuple[RowCopy, dict[str, str]]:
        runner_id = self._source.bound_runner_id()
        counts: dict[str, int] = {}
        destination = connection_for(self._destination, transaction)
        copy = RowCopy(runner_id, {})
        with connection_in(self._source, source, "copy_runner_tables") as read:
            workspaces = {name: workspace_ids.get(name, name) for name in bound_workspaces}
            for table in _RUNNER_TABLES:
                if table in CARRIED_OUTBOX_TABLES:
                    continue
                rows = source_rows(table, self._source.select(table), read)
                for row in rows:
                    old = row.get(WORKSPACE_COLUMN)
                    if old is not None and not table.c[WORKSPACE_COLUMN].info.get("route_workspace"):
                        new = workspace_ids.get(str(old), str(old))
                        workspaces[str(old)] = new
                        row[WORKSPACE_COLUMN] = new
                self._insert(destination, copy, table, rows)
                counts[table.name] = len(rows)
            carry_outbox_rows(self._source, read, self._destination, destination)
        _log.info("runner rows copied", runner_id=runner_id, rows=sum(counts.values()), tables=len(counts))

        return copy, workspaces

    def _insert(self, destination: Connection, copy: RowCopy, table: Table, rows: list[dict[str, Any]]) -> None:
        """Insert ``rows`` into ``table`` on the destination, every surrogate key issued by the destination in source
        key order: row by row, each issued key recorded in the copy, where another table refers to the table; in one
        statement otherwise."""
        key = surrogate_key(table)
        values = [
            {
                name: value
                for name, value in remapped(table, row, copy).items()
                if name != RUNNER_COLUMN and (key is None or name != key.name)
            }
            for row in rows
        ]
        if not values:
            return
        if key is None or table.name not in _REFERRED:
            destination.execute(self._destination.insert(table), values)
            return
        issued = copy.issued.setdefault(table.name, {})
        for row, value in zip(rows, values, strict=True):
            result = destination.execute(self._destination.insert(table).values(**value))
            issued[row[key.name]] = _issued_key(result)


def _issued_key(result: CursorResult[Any]) -> int:
    """The surrogate key the destination issued for the row ``result`` inserted."""
    key = result.inserted_primary_key
    assert key is not None
    return int(key[0])


class RunnerRowRemovalStore:
    # Declared bulk-transfer exception: removal spans every runner table the source revision holds.

    def __init__(self, store: RunnerStoreConnections) -> None:
        self._store = store

    def remove_runner_rows(self, *, keep_counters: bool, transaction: RunnerTransaction) -> None:
        runner_id = self._store.bound_runner_id()
        kept: set[Table] = {schema.outbox_counters} if keep_counters else set()
        deleted = 0
        conn = connection_for(self._store, transaction)
        held = set(inspect(conn).get_table_names())
        for table in _RUNNER_TABLES:
            if table not in kept and table.name in held:
                deleted += conn.execute(self._store.delete(table)).rowcount
        _log.info("runner rows removed", runner_id=runner_id, rows=deleted, counters_kept=keep_counters)


_runner_transfer_store_conforms: type[IRunnerTransfer] = RunnerTransferStore


_runner_row_removal_store_conforms: type[IRunnerRowRemoval] = RunnerRowRemovalStore
