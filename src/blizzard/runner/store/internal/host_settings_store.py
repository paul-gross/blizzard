"""Transactional host settings adapter (package-private).

Host-scoped: its statements carry no runner equality, and it names no runner-scoped table."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from functools import partial
from typing import Any

from sqlalchemy import Connection, and_, select

from blizzard.foundation.clock import IClock
from blizzard.foundation.config_keys import ConfigView
from blizzard.foundation.host_record_kind import HOST_RECORD_KIND
from blizzard.foundation.settings_record.validator import Validate
from blizzard.foundation.settings_record.vocabulary import Change, Door, FieldChange
from blizzard.runner.settings.ports import (
    HostSettingsChange,
    IApplyHandle,
    IApplySettingsRecord,
    IWriteHostSettings,
    SettingsSnapshot,
)
from blizzard.runner.settings.writes import SettingsWrites
from blizzard.runner.store.internal.apply_handle import apply_of
from blizzard.runner.store.internal.host_settings_record import HostSettingsRecord
from blizzard.runner.store.internal.settings_diff import change_diff
from blizzard.runner.store.internal.transactions import connection_for
from blizzard.runner.store.schema import host_setting_changes, host_setting_entries
from blizzard.runner.store.scoped import RunnerStoreConnections
from blizzard.runner.transactions import LockedRunnerTransaction, host_settings_lock


class HostSettingsStore:
    def __init__(self, store: RunnerStoreConnections, clock: IClock) -> None:
        self._store = store
        self._record = HostSettingsRecord(clock)
        self._writes = SettingsWrites(
            self._record, partial(self._record.append_change, record_kind=HOST_RECORD_KIND, record_key=None)
        )

    def snapshot(self) -> SettingsSnapshot:
        with self._store.read_transaction() as conn:
            return SettingsSnapshot(self._record.revision(conn), self._record.entries(conn))

    def revision(self) -> int:
        with self._store.read_transaction() as conn:
            return self._record.revision(conn)

    def changes(
        self,
        *,
        limit: int,
        before: int | None = None,
        record_kind: str | None = None,
        record_key: str | None = None,
    ) -> tuple[HostSettingsChange, ...]:
        stmt = select(host_setting_changes).order_by(host_setting_changes.c.id.desc()).limit(limit)
        if before is not None:
            stmt = stmt.where(host_setting_changes.c.id < before)
        if record_kind is not None:
            stmt = stmt.where(host_setting_changes.c.record_kind == record_kind)
        if record_key is not None:
            stmt = stmt.where(host_setting_changes.c.record_key == record_key)
        with self._store.read_transaction() as conn:
            return tuple(_change(row) for row in conn.execute(stmt))

    def snapshot_with_provenance(self) -> tuple[SettingsSnapshot, Mapping[str, HostSettingsChange]]:
        with self._store.read_transaction() as conn:
            snapshot = SettingsSnapshot(self._record.revision(conn), self._record.entries(conn))
            # Each entry carries the revision that last moved it, so no history scan finds its newest change.
            joined = host_setting_entries.join(
                host_setting_changes,
                and_(
                    host_setting_entries.c.revision == host_setting_changes.c.revision,
                    host_setting_changes.c.record_kind == HOST_RECORD_KIND,
                ),
            )
            stmt = select(host_setting_entries.c.key, *host_setting_changes.c).select_from(joined)
            return snapshot, {row.key: _change(row) for row in conn.execute(stmt)}

    def lock_locked(self, handle: IApplyHandle) -> None:
        """Take the host record's lock on the apply's transaction."""
        self._record.lock(apply_of(handle).conn)

    def snapshot_locked(self, handle: IApplyHandle) -> SettingsSnapshot:
        conn = apply_of(handle).conn
        return SettingsSnapshot(self._record.revision(conn), self._record.entries(conn))

    def write_locked(
        self,
        handle: IApplyHandle,
        change: Change,
        *,
        if_match: int | None,
        validate: Validate,
        door: Door,
        actor: str,
        apply_id: str | None,
    ) -> tuple[FieldChange, ...]:
        return self._writes.apply(
            apply_of(handle).conn,
            change,
            if_match=if_match,
            validate=validate,
            door=door,
            actor=actor,
            apply_id=apply_id,
        )

    def seed(
        self,
        source: ConfigView,
        keys: Sequence[str],
        *,
        validate: Validate,
        transaction: LockedRunnerTransaction,
    ) -> None:
        conn = self._writable(transaction)
        self._writes.seed(conn, source, keys, validate=validate)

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
        """The unit's connection, for a unit locking the host settings key, with the record's row in place."""
        conn = connection_for(self._store, transaction, key=host_settings_lock())
        self._record.lock(conn)
        return conn


_store_conforms: type[IWriteHostSettings] = HostSettingsStore
_apply_member_conforms: type[IApplySettingsRecord] = HostSettingsStore


def _change(row: Any) -> HostSettingsChange:
    return HostSettingsChange(
        row.id,
        row.recorded_at,
        row.revision,
        row.op,
        row.door,
        row.actor,
        row.apply_id,
        change_diff(row.diff),
        row.record_kind,
        row.record_key,
    )
