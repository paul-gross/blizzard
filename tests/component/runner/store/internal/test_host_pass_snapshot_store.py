"""The host-pass snapshot adapter (component tier): the host's settings and both kinds' records on one read
transaction, so a write moving several of them is seen whole or not at all."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.support.runner_fakes import make_store
from tests.support.runner_units import host_records_unit
from tests.support.scaffolding import count_queries
from tests.support.straddle import read_straddling
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.host_record_kind import RecordKind
from winter_fleet.foundation.settings_record.vocabulary import Change, Entry
from winter_fleet.runner.host_records.model import HostRecord, HostRecordsSnapshot, RecordActor, RecordWrite
from winter_fleet.runner.settings.ports import SettingsSnapshot
from winter_fleet.runner.store.internal.host_lock_store import HostLockStore
from winter_fleet.runner.store.internal.host_pass_snapshot_store import HostPassSnapshotStore
from winter_fleet.runner.store.internal.host_record_store import HostSubscriptionStore, HostWorkspaceStore
from winter_fleet.runner.store.internal.host_settings_store import HostSettingsStore
from winter_fleet.runner.store.internal.transactions import RunnerTransactions
from winter_fleet.runner.transactions import host_records_lock, host_settings_lock

_AT = datetime(2026, 11, 29, tzinfo=UTC)
_BY = RecordActor(actor="ada", door="api", at=_AT)


class _Host:
    def __init__(self, tmp_path: Path) -> None:
        store = make_store(f"sqlite:///{tmp_path / 'host.db'}")
        clock = FixedClock(_AT)
        self.engine = store.engine
        self.settings = HostSettingsStore(store.connections, clock)
        self.workspaces = HostWorkspaceStore(store.connections, clock)
        self.subscriptions = HostSubscriptionStore(store.connections, clock)
        self.snapshot = HostPassSnapshotStore(store.connections, clock)
        self._transactions = RunnerTransactions(store.connections, HostLockStore())

    def create(self, kind: RecordKind, key: str, **settings: object) -> RecordWrite:
        write = HostRecord.created(kind, key, settings)
        records = self.workspaces if kind is RecordKind.WORKSPACE else self.subscriptions
        with host_records_unit(records) as transaction:
            records.apply(write, _BY, transaction=transaction)
        return write

    def apply(self, entries: dict[str, object], *records: RecordWrite) -> None:
        """One document apply's unit: ``entries`` and ``records`` committed together."""
        with self._transactions.begin() as unit:
            locked = unit.lock_set(
                keys=[
                    host_settings_lock(),
                    host_records_lock(RecordKind.WORKSPACE),
                    host_records_lock(RecordKind.SUBSCRIPTION),
                ]
            )
            self.settings.write(
                Change("edit", sets=entries),
                if_match=self.settings.revision(),
                validate=lambda _entries: {},
                door="apply",
                actor="ada",
                apply_id="apply_1",
                transaction=locked,
            )
            for write in records:
                store = self.workspaces if write.record.kind is RecordKind.WORKSPACE else self.subscriptions
                store.apply(write, _BY, transaction=locked)

    def read_apart(self) -> tuple[SettingsSnapshot, HostRecordsSnapshot]:
        """The same state as the record adapters read it."""
        return self.settings.snapshot(), HostRecordsSnapshot.of(
            self.workspaces.records(retired=True), self.subscriptions.records(retired=True)
        )


@pytest.mark.parametrize("after", ["FROM host_settings ", "FROM host_setting_entries", "FROM host_workspaces"])
def test_an_apply_committed_between_the_reads_is_seen_not_at_all(tmp_path: Path, after: str) -> None:
    host = _Host(tmp_path)
    old = host.create(RecordKind.WORKSPACE, "ws-a", root="/srv/a", provider="basic")
    host.create(RecordKind.SUBSCRIPTION, "sub-a", provider="anthropic")
    host.apply({"tick_seconds": 5})
    before = host.snapshot.snapshot()
    retire = old.record.retire()
    assert retire is not None

    def apply() -> None:
        host.apply(
            {"tick_seconds": 9},
            retire,
            HostRecord.created(RecordKind.WORKSPACE, "ws-b", {"root": "/srv/b", "provider": "basic"}),
            HostRecord.created(RecordKind.SUBSCRIPTION, "sub-b", {"provider": "anthropic"}),
        )

    straddled = read_straddling(host.engine, host.snapshot.snapshot, after=after, write=apply)

    assert straddled == before
    settings, records = host.snapshot.snapshot()
    assert (settings.revision, settings.entries["tick_seconds"]) == (before[0].revision + 1, Entry(9))
    assert [record.key for record in records.workspaces] == ["ws-b"]
    assert [record.key for record in records.retired_workspaces] == ["ws-a"]
    assert [record.key for record in records.subscriptions] == ["sub-a", "sub-b"]


def test_both_kinds_are_read_together_without_the_settings(tmp_path: Path) -> None:
    host = _Host(tmp_path)
    host.create(RecordKind.WORKSPACE, "ws-a", root="/srv/a")
    before = host.snapshot.records()

    straddled = read_straddling(
        host.engine,
        host.snapshot.records,
        after="FROM host_workspaces",
        write=lambda: host.apply(
            {"tick_seconds": 9}, HostRecord.created(RecordKind.SUBSCRIPTION, "sub-a", {"provider": "anthropic"})
        ),
    )

    assert straddled == before
    assert [record.key for record in host.snapshot.records().subscriptions] == ["sub-a"]


def test_it_reads_each_record_as_the_record_adapters_do(tmp_path: Path) -> None:
    host = _Host(tmp_path)
    assert host.snapshot.snapshot() == (SettingsSnapshot(0, {}), HostRecordsSnapshot()) == host.read_apart()

    host.create(RecordKind.WORKSPACE, "ws-b", root="/srv/b")
    gone = host.create(RecordKind.WORKSPACE, "ws-a", root="/srv/a")
    host.create(RecordKind.SUBSCRIPTION, "sub-a", provider="anthropic", name="Team")
    dropped = host.create(RecordKind.SUBSCRIPTION, "sub-b", provider="anthropic")
    for store, write in ((host.workspaces, gone), (host.subscriptions, dropped)):
        retire = write.record.retire()
        assert retire is not None
        with host_records_unit(store) as transaction:
            store.apply(retire, _BY, transaction=transaction)
    host.apply({"tick_seconds": 5})

    settings, records = host.snapshot.snapshot()

    assert (settings, records) == host.read_apart()
    assert host.snapshot.records() == records
    assert [record.key for record in records.workspaces] == ["ws-b"]
    assert [record.key for record in records.retired_workspaces] == ["ws-a"]
    assert [(record.key, record.setting("provider")) for record in records.subscriptions] == [("sub-a", "anthropic")]


def test_its_statement_count_does_not_grow_with_the_records(tmp_path: Path) -> None:
    host = _Host(tmp_path)

    def grow(start: int, end: int) -> None:
        for index in range(start, end):
            host.create(RecordKind.WORKSPACE, f"ws-{index}", root="/srv")
            host.create(RecordKind.SUBSCRIPTION, f"sub-{index}", provider="anthropic")

    grow(0, 1)
    one = count_queries(host.engine, host.snapshot.snapshot)
    grow(1, 20)

    assert one == count_queries(host.engine, host.snapshot.snapshot) == 5  # SQLite BEGIN plus four SELECTs.
