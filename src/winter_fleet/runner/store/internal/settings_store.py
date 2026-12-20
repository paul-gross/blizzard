"""Transactional runner settings adapter."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import Connection

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.config_keys import ConfigView
from winter_fleet.foundation.settings_record.validator import Validate
from winter_fleet.foundation.settings_record.vocabulary import Change, Door, FieldChange
from winter_fleet.runner.hosting.model import RunnerAdmission
from winter_fleet.runner.hosting.ports import IWriteAdmittedSettings
from winter_fleet.runner.settings.ports import (
    IWriteRunnerSettings,
    SettingsChange,
    SettingsSnapshot,
)
from winter_fleet.runner.settings.writes import SettingsWrites
from winter_fleet.runner.store.internal.settings_diff import change_diff
from winter_fleet.runner.store.internal.settings_record import RunnerSettingsRecord
from winter_fleet.runner.store.internal.transactions import connection_for, read_in
from winter_fleet.runner.store.schema import runner_identity, runner_setting_changes, runner_setting_entries
from winter_fleet.runner.store.scoped import RunnerStoreConnections
from winter_fleet.runner.transactions import LockedRunnerTransaction, RunnerReadTransaction, runner_lock

#: The area whose tables this module writes, matched against each table's ``info["owner"]``.
AREA = "settings"

_NO_IDENTITY = "runner settings require a retained runner identity"


class RunnerSettingsStore:
    def __init__(self, store: RunnerStoreConnections, clock: IClock) -> None:
        self._store = store
        self._record = RunnerSettingsRecord(store, clock)
        self._writes = SettingsWrites(self._record, self._record.append_change)

    def snapshot(self, *, transaction: RunnerReadTransaction | None = None) -> SettingsSnapshot:
        with read_in(self._store, transaction, "snapshot") as conn:
            return SettingsSnapshot(self._record.revision(conn), self._record.entries(conn))

    def changes(self, *, limit: int, before: int | None = None) -> tuple[SettingsChange, ...]:
        stmt = self._store.select(runner_setting_changes).order_by(runner_setting_changes.c.id.desc()).limit(limit)
        if before is not None:
            stmt = stmt.where(runner_setting_changes.c.id < before)
        with self._store.read_transaction() as conn:
            return tuple(_change(row) for row in conn.execute(stmt))

    def provenance(self) -> dict[str, SettingsChange]:
        with self._store.read_transaction() as conn:
            return self._provenance(conn)

    def snapshot_with_provenance(self) -> tuple[SettingsSnapshot, Mapping[str, SettingsChange]]:
        with self._store.read_transaction() as conn:
            snapshot = SettingsSnapshot(self._record.revision(conn), self._record.entries(conn))
            return snapshot, self._provenance(conn)

    def _provenance(self, conn: Connection) -> dict[str, SettingsChange]:
        # Each entry carries the revision that last moved it, so no history scan is
        # needed to find its newest change. Join on both runner and revision.
        joined = self._store.scope_join(
            runner_setting_entries,
            runner_setting_changes,
            runner_setting_entries.c.revision == runner_setting_changes.c.revision,
        )
        stmt = self._store.select(joined, runner_setting_entries.c.key, *runner_setting_changes.c)
        return {row.key: _change(row) for row in conn.execute(stmt)}

    def create_admitted(self, admission: RunnerAdmission, *, transaction: LockedRunnerTransaction) -> int:
        conn = connection_for(self._store, transaction, key=runner_lock(self._store.bound_runner_id()))
        revision = self._record.bump_revision(conn)
        self._record.write_entries(conn, admission.entries, revision=revision)
        self._record.append_change(
            conn,
            diff=admission.diff(),
            op="create",
            door=admission.door,
            actor=admission.actor,
            apply_id=None,
            revision=revision,
        )
        return revision

    def seed(
        self,
        file: ConfigView,
        keys: Sequence[str],
        *,
        validate: Validate,
        aliases: Mapping[str, str] | None = None,
        transaction: LockedRunnerTransaction,
    ) -> None:
        conn = self._writable(transaction)
        self._writes.seed(conn, file, keys, validate=validate, aliases=aliases)

    def write(
        self,
        change: Change,
        *,
        if_match: int | None,
        validate: Validate,
        door: Door,
        actor: str,
        apply_id: str | None = None,
        transaction: LockedRunnerTransaction,
    ) -> tuple[FieldChange, ...]:
        conn = self._writable(transaction)
        return self._writes.apply(
            conn, change, if_match=if_match, validate=validate, door=door, actor=actor, apply_id=apply_id
        )

    def _writable(self, transaction: LockedRunnerTransaction) -> Connection:
        """The unit's connection, for a unit locking the bound runner's key and a runner that has its identity."""
        conn = connection_for(self._store, transaction, key=runner_lock(self._store.bound_runner_id()))
        if conn.execute(self._store.select(runner_identity, runner_identity.c.runner_id)).first() is None:
            raise ValueError(_NO_IDENTITY)
        return conn


_store_conforms: type[IWriteRunnerSettings] = RunnerSettingsStore
_admitted_settings_conforms: type[IWriteAdmittedSettings] = RunnerSettingsStore


def _change(row: Any) -> SettingsChange:
    return SettingsChange(
        row.id, row.recorded_at, row.revision, row.op, row.door, row.actor, row.apply_id, change_diff(row.diff)
    )
