"""The adapter reading what a host pass resolves from (package-private).

Host-scoped and read-only: the host's settings and its workspace and subscription records on one read transaction, so
a pass never sees part of a write that moved several of them. Its statements carry no runner equality, and it names no
runner-scoped table."""

from __future__ import annotations

from sqlalchemy import Connection

from winter_fleet.foundation.clock import IClock
from winter_fleet.runner.host_records.model import HostRecordsSnapshot
from winter_fleet.runner.settings.ports import IReadHostPassSnapshot, SettingsSnapshot
from winter_fleet.runner.store.internal.host_record_rows import SUBSCRIPTION_ROWS, WORKSPACE_ROWS
from winter_fleet.runner.store.internal.host_settings_record import HostSettingsRecord
from winter_fleet.runner.store.scoped import RunnerStoreConnections


class HostPassSnapshotStore:
    def __init__(self, store: RunnerStoreConnections, clock: IClock) -> None:
        self._store = store
        self._settings = HostSettingsRecord(clock)

    def snapshot(self) -> tuple[SettingsSnapshot, HostRecordsSnapshot]:
        with self._store.read_transaction() as conn:
            settings = SettingsSnapshot(self._settings.revision(conn), self._settings.entries(conn))
            return settings, _records(conn)

    def records(self) -> HostRecordsSnapshot:
        with self._store.read_transaction() as conn:
            return _records(conn)


def _records(conn: Connection) -> HostRecordsSnapshot:
    return HostRecordsSnapshot.of(WORKSPACE_ROWS.every(conn), SUBSCRIPTION_ROWS.every(conn))


_pass_snapshot_conforms: type[IReadHostPassSnapshot] = HostPassSnapshotStore
