"""SQLAlchemy adapter for the host half of a runner transfer (package-private): its host-row merge and ingest record.

Host-scoped: every statement here names a host table, so none carries a runner equality; the ingest record names its
runner explicitly. Each host table's treatment is
the one it declares (``info["transfer"]``), applied over the schema's host tables in the order their reference
declarations put them; no list of them is kept here."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import Connection, Table, and_, or_, select

from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.store.batching import id_batches
from winter_fleet.foundation.store.utc import UtcDateTime
from winter_fleet.runner.store import schema
from winter_fleet.runner.store.internal.row_transfer import (
    WORKSPACE_COLUMN,
    in_reference_order,
    remapped,
    source_rows,
    surrogate_key,
)
from winter_fleet.runner.store.internal.transactions import connection_for, connection_in
from winter_fleet.runner.store.schema import host_ingests
from winter_fleet.runner.store.scoped import RunnerStoreConnections
from winter_fleet.runner.transactions import RunnerReadTransaction, RunnerTransaction
from winter_fleet.runner.transfer.rows import (
    CarriedHostRows,
    HostIngest,
    IWriteHostIngestRepository,
    RowCopy,
    WorkspacePromptConflict,
)

#: The area whose tables this module writes, matched against each table's ``info["owner"]``.
AREA = "host_ingest"

_log = get_logger("winter_fleet.runner.store")

#: Every host-scoped table a transfer carries, a referred-to table before each table naming it.
_CARRIED: tuple[Table, ...] = tuple(
    in_reference_order(
        t
        for t in schema.metadata.sorted_tables
        if t.info["scope"] == "host" and t.info["transfer"] != schema.HOST_TRANSFER_NONE
    )
)


class HostIngestStore:
    """Read-write adapter over the host's ingest record, and the host half of every copy into this store."""

    def __init__(self, store: RunnerStoreConnections) -> None:
        self._store = store

    def latest_host_ingest(self, runner_id: str) -> HostIngest | None:
        rows = self._store.all(
            select(host_ingests)
            .where(host_ingests.c.runner_id == runner_id)
            .order_by(host_ingests.c.id.desc())
            .limit(1)
        )
        if not rows:
            return None
        row = rows[0]
        return HostIngest(
            runner_id=str(row.runner_id),
            source=str(row.source),
            source_alive_at=row.source_alive_at,
            ingested_at=row.ingested_at,
        )

    def carried_host_rows(self, *, transaction: RunnerReadTransaction) -> CarriedHostRows:
        with connection_in(self._store, transaction, "carried_host_rows") as source:
            return CarriedHostRows({t.name: source_rows(t, select(t), source) for t in _CARRIED})

    def merge_host_rows(
        self, copy: RowCopy, rows: CarriedHostRows, *, workspaces: Mapping[str, str], transaction: RunnerTransaction
    ) -> None:
        destination = connection_for(self._store, transaction)
        carried = 0
        for table in _CARRIED:
            treatment = table.info["transfer"]
            batch_rows = rows.tables[table.name]
            if treatment == schema.HOST_TRANSFER_WORKSPACE:
                batch_rows = [
                    {**row, WORKSPACE_COLUMN: workspaces[old]}
                    for row in batch_rows
                    if (old := row[WORKSPACE_COLUMN]) in workspaces
                ]
            for batch in id_batches(batch_rows):
                if treatment == schema.HOST_TRANSFER_MERGE:
                    carried += _merge_by_key(destination, table, batch)
                elif treatment == schema.HOST_TRANSFER_APPEND:
                    carried += _append(destination, copy, table, batch)
                elif treatment == schema.HOST_TRANSFER_WORKSPACE:
                    carried += _carry_workspace_rows(destination, table, batch)
        _log.info("host rows merged", runner_id=copy.runner_id, rows=carried)

    def record_host_ingest(self, ingest: HostIngest, *, transaction: RunnerTransaction) -> None:
        destination = connection_for(self._store, transaction)
        destination.execute(
            host_ingests.insert().values(
                runner_id=ingest.runner_id,
                source=ingest.source,
                source_alive_at=ingest.source_alive_at,
                ingested_at=ingest.ingested_at,
            )
        )
        _log.info("host ingest recorded", runner_id=ingest.runner_id, source=ingest.source)


def _matching(table: Table, row: Mapping[str, Any]) -> Any:
    """Every column of ``row`` equal to the same column of a destination row, a ``NULL`` matching a ``NULL``."""
    return and_(*(table.c[name].is_(None) if value is None else table.c[name] == value for name, value in row.items()))


def _held(
    destination: Connection, table: Table, names: Sequence[str], batch: Sequence[Mapping[str, Any]], *extra: Any
) -> list[dict[str, Any]]:
    """Every destination row matching some row of ``batch`` on ``names`` — one read, narrowed by the batch's values,
    never the whole table; ``extra`` columns are read beside ``names``."""
    restrictions = {_identity(names, row): _matching(table, {n: row[n] for n in names}) for row in batch}
    if not restrictions:
        return []
    query = select(*(table.c[n] for n in names), *extra).where(or_(*restrictions.values()))
    return [dict(row) for row in destination.execute(query).mappings()]


def _identity(names: Sequence[str], row: Mapping[str, Any]) -> tuple[Any, ...]:
    return tuple(row[n] for n in names)


def _merge_by_key(destination: Connection, table: Table, batch: Sequence[Mapping[str, Any]]) -> int:
    """Insert each row of ``batch`` unless the destination holds a row under its primary key; how many were
    inserted."""
    names = [column.name for column in table.primary_key.columns]
    held = {_identity(names, row) for row in _held(destination, table, names, batch)}
    inserted = 0
    for row in batch:
        key = _identity(names, row)
        if key in held:
            continue
        destination.execute(table.insert().values(**row))
        held.add(key)
        inserted += 1
    return inserted


def _append(destination: Connection, copy: RowCopy, table: Table, batch: Sequence[Mapping[str, Any]]) -> int:
    """Append each row of ``batch`` under a key the destination issues, its references rewritten, unless the
    destination holds a row identical to it apart from that key — the lowest such key standing for it, a row appended
    earlier in the batch included; record which destination row stands for each, and how many were appended."""
    key = surrogate_key(table)
    assert key is not None, f"{table.name} declares an appended transfer but has no surrogate key"
    names = [column.name for column in table.columns if column.name != key.name]
    issued = copy.issued.setdefault(table.name, {})
    values = [{n: v for n, v in remapped(table, row, copy).items() if n != key.name} for row in batch]
    held: dict[tuple[Any, ...], int] = {}
    for row in _held(destination, table, names, values, key):
        identity = _identity(names, row)
        held[identity] = min(held.get(identity, row[key.name]), row[key.name])
    appended = 0
    for row, carried in zip(batch, values, strict=True):
        identity = _identity(names, carried)
        if identity not in held:
            inserted = destination.execute(table.insert().values(**carried)).inserted_primary_key
            assert inserted is not None
            held[identity] = int(inserted[0])
            appended += 1
        issued[row[key.name]] = held[identity]
    return appended


def _carry_workspace_rows(destination: Connection, table: Table, batch: Sequence[Mapping[str, Any]]) -> int:
    """Insert each row of ``batch`` unless the destination holds a row for its workspace: that row's content must
    equal the row's, its instants aside, or the transfer refuses. How many were inserted."""
    content = [c.name for c in table.columns if c.name != WORKSPACE_COLUMN and not isinstance(c.type, UtcDateTime)]
    held = {
        row[WORKSPACE_COLUMN]: row
        for row in _held(destination, table, [WORKSPACE_COLUMN], batch, *(table.c[n] for n in content))
    }
    inserted = 0
    for row in batch:
        ours = held.get(row[WORKSPACE_COLUMN])
        if ours is None:
            destination.execute(table.insert().values(**row))
            held[row[WORKSPACE_COLUMN]] = dict(row)
            inserted += 1
            continue
        theirs, mine = {n: row[n] for n in content}, {n: ours[n] for n in content}
        if theirs != mine:
            raise WorkspacePromptConflict(str(row[WORKSPACE_COLUMN]), held=_shown(mine), offered=_shown(theirs))
    return inserted


def _shown(content: Mapping[str, Any]) -> str:
    return str(next(iter(content.values()))) if len(content) == 1 else str(dict(content))


_host_ingest_store_conforms: type[IWriteHostIngestRepository] = HostIngestStore
