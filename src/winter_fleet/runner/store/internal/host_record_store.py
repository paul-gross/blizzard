"""SQLAlchemy adapters for the host's workspace and subscription records (package-private).

Host-scoped: a workspace or subscription is a fact about this host, never a runner's, so no statement here carries a
runner equality or names a runner-scoped table. Each kind's row, its lifecycle facts and its change row are written in
one transaction; a write decided against a revision the row no longer holds is refused, so no two writers both
commit."""

from __future__ import annotations

import json

from sqlalchemy import Connection, select

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.settings_record.refusals import SettingsRevisionConflict
from winter_fleet.runner.host_records.model import HostRecord, RecordActor, RecordExists, RecordFactOp, RecordWrite
from winter_fleet.runner.host_records.ports import IWriteHostRecordRepository
from winter_fleet.runner.store.internal.host_record_rows import SUBSCRIPTION_ROWS, WORKSPACE_ROWS, HostRecordRows
from winter_fleet.runner.store.internal.host_settings_record import HostSettingsRecord
from winter_fleet.runner.store.internal.transactions import connection_for, read_in
from winter_fleet.runner.store.scoped import RunnerStoreConnections
from winter_fleet.runner.transactions import LockedRunnerTransaction, RunnerReadTransaction, host_records_lock

#: The area whose tables this module writes, matched against each table's ``info["owner"]``.
AREA = "host_settings"

_log = get_logger("winter_fleet.runner.store")


class _HostRecordStore:
    """One kind's records over its row table and its fact table, as ``_of`` describes them."""

    _of: HostRecordRows

    def __init__(self, store: RunnerStoreConnections, clock: IClock) -> None:
        self._store = store
        self._changes = HostSettingsRecord(clock)

    def record(self, key: str) -> HostRecord | None:
        with self._store.read_transaction() as conn:
            row = conn.execute(self._of.select().where(self._of.key_column(self._of.rows) == key)).first()
        return self._of.record(row) if row is not None else None

    def records(
        self, *, retired: bool = False, transaction: RunnerReadTransaction | None = None
    ) -> tuple[HostRecord, ...]:
        with read_in(self._store, transaction, "records") as conn:
            every = self._of.every(conn)
        return tuple(record for record in every if retired or not record.retired)

    def apply(self, write: RecordWrite, by: RecordActor, *, transaction: LockedRunnerTransaction) -> None:
        conn = connection_for(self._store, transaction, key=host_records_lock(self._of.kind))
        self._apply(conn, write, by)

    def _apply(self, conn: Connection, write: RecordWrite, by: RecordActor) -> None:
        """Write ``write`` on ``conn``: the row, its fact and its change row."""
        record = write.record
        key_column = self._of.key_column(self._of.rows)
        if write.creates():
            if conn.execute(select(key_column).where(key_column == record.key)).first() is not None:
                raise RecordExists(self._of.kind, record.key)
            conn.execute(
                self._of.rows.insert().values(
                    {self._of.key: record.key, "created_at": by.at, "revision": record.revision, **self._row(record)}
                )
            )
        else:
            moved = conn.execute(
                self._of.rows.update()
                .where(key_column == record.key, self._of.rows.c.revision == write.prior)
                .values(revision=record.revision, **self._row(record))
            ).rowcount
            if not moved:
                held = conn.execute(select(self._of.rows.c.revision).where(key_column == record.key)).scalar()
                raise SettingsRevisionConflict(int(held or 0), write.prior)
        if write.fact is not None:
            self._append_fact(conn, record.key, write.fact, by)
        self._changes.append_change(
            conn,
            diff=write.diff,
            op=write.op,
            door=by.door,
            actor=by.actor,
            apply_id=by.apply_id,
            revision=record.revision,
            record_kind=str(self._of.kind),
            record_key=record.key,
        )
        _log.debug("host record stored", kind=str(self._of.kind), key=record.key, op=write.op, revision=record.revision)

    def _row(self, record: HostRecord) -> dict[str, object]:
        settings = dict(record.settings)
        own = {column: str(settings.pop(column, "")) for column in self._of.columns}
        return {"settings": json.dumps(settings, sort_keys=True), **own}

    def _append_fact(self, conn: Connection, key: str, op: RecordFactOp, by: RecordActor) -> None:
        conn.execute(
            self._of.facts.insert().values(
                {self._of.key: key, "recorded_at": by.at, "op": str(op), "actor": by.actor, "door": by.door}
            )
        )


class HostWorkspaceStore(_HostRecordStore):
    """Read-write adapter over the host's workspaces and their lifecycle facts."""

    _of = WORKSPACE_ROWS


class HostSubscriptionStore(_HostRecordStore):
    """Read-write adapter over the host's subscriptions and their lifecycle facts."""

    _of = SUBSCRIPTION_ROWS


_workspace_store_conforms: type[IWriteHostRecordRepository] = HostWorkspaceStore
_subscription_store_conforms: type[IWriteHostRecordRepository] = HostSubscriptionStore
