"""Every standalone settings and record write runs only on a caller's unit that locks its record's key: an unlocked
token, or a locked one covering another key, is refused with :class:`TransactionMisuse` and writes nothing, while its
own key or an offline unit commits it — real adapters, real lock rows."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest
import sqlalchemy as sa

from tests.support.marks import mark_images
from tests.support.runner_fakes import make_store, runner_store_errors
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.config_keys import ConfigView
from winter_fleet.foundation.host_record_kind import RecordKind
from winter_fleet.foundation.settings_record.vocabulary import Change, Entry
from winter_fleet.foundation.store.unit_errors import TransactionMisuse
from winter_fleet.runner.config_keys import HOST_REGISTRY
from winter_fleet.runner.host_records.model import HostRecord, HostRecordsSnapshot, RecordActor
from winter_fleet.runner.hub.identity import RunnerIdentity
from winter_fleet.runner.settings.authoring import HostSettingsApplication, HostSettingsRecords
from winter_fleet.runner.settings.ports import IWriteRunnerSettings
from winter_fleet.runner.store.internal.host_lock_store import HostLockStore
from winter_fleet.runner.store.internal.host_record_store import HostSubscriptionStore, HostWorkspaceStore
from winter_fleet.runner.store.internal.host_settings_store import HostSettingsStore
from winter_fleet.runner.store.internal.identity_store import RunnerIdentityStore
from winter_fleet.runner.store.internal.settings_store import RunnerSettingsStore
from winter_fleet.runner.store.internal.transactions import RunnerOfflineUnits, RunnerTransactions
from winter_fleet.runner.store.scoped import RunnerStoreConnections
from winter_fleet.runner.transactions import (
    LockedRunnerTransaction,
    RunnerLockKey,
    host_records_lock,
    host_settings_lock,
    runner_lock,
)

_AT = datetime(2026, 12, 1, tzinfo=UTC)
_BY = RecordActor(actor="ada", door="api", at=_AT)
_CLOCK = FixedClock(_AT)
_OTHER = runner_lock("rn_other")


def _valid(entries: Mapping[str, Entry]) -> Mapping[str, str]:
    return {}


class _Host:
    """One store, with the bound runner's identity retained unless ``identified`` is false."""

    def __init__(self, tmp_path: Path, *, identified: bool = True) -> None:
        store = make_store(f"sqlite:///{tmp_path / 'host.db'}")
        self.engine = store.engine
        self.connections = store.connections
        self.runner_id = store.connections.bound_runner_id()
        if identified:
            self.identify(self.connections)

    def identify(self, connections: RunnerStoreConnections) -> None:
        RunnerIdentityStore(connections).record_runner_identity(
            RunnerIdentity(connections.bound_runner_id(), connections.bound_runner_id(), _AT)
        )

    def bound(self, runner_id: str) -> RunnerStoreConnections:
        return RunnerStoreConnections(self.engine, runner_store_errors(), runner_id)

    def transactions(self) -> RunnerTransactions:
        return RunnerTransactions(self.connections, HostLockStore())

    def offline(self) -> RunnerOfflineUnits:
        return RunnerOfflineUnits(self.connections, HostLockStore())

    def count(self, table: str) -> int:
        with self.engine.connect() as conn:
            return conn.execute(sa.text(f"SELECT count(*) FROM {table}")).scalar_one()

    def written(self) -> tuple[int, int, int, int]:
        """The rows any of the six writes leaves: each record's audit and the records themselves."""
        return (
            self.count("runner_setting_changes"),
            self.count("host_setting_changes"),
            self.count("host_workspaces"),
            self.count("host_subscriptions"),
        )

    def lock_rows(self) -> set[tuple[str, str]]:
        with self.engine.connect() as conn:
            return {(row.namespace, row.key) for row in conn.execute(sa.text("SELECT namespace, key FROM store_locks"))}


_Write = Callable[[_Host, LockedRunnerTransaction], object]


def _runner_write(host: _Host, transaction: LockedRunnerTransaction) -> object:
    return RunnerSettingsStore(host.connections, _CLOCK).write(
        Change("edit", sets={"agents": 2}),
        if_match=0,
        validate=_valid,
        door="cli",
        actor="test",
        transaction=transaction,
    )


def _runner_seed(host: _Host, transaction: LockedRunnerTransaction) -> object:
    RunnerSettingsStore(host.connections, _CLOCK).seed(
        ConfigView.unchecked({"agents": 2}), ("agents",), validate=_valid, transaction=transaction
    )
    return None


def _host_write(host: _Host, transaction: LockedRunnerTransaction) -> object:
    return HostSettingsStore(host.connections, _CLOCK).write(
        Change("edit", sets={"tick_seconds": 5}),
        if_match=0,
        validate=_valid,
        door="cli",
        actor="test",
        transaction=transaction,
    )


def _host_seed(host: _Host, transaction: LockedRunnerTransaction) -> object:
    HostSettingsStore(host.connections, _CLOCK).seed(
        ConfigView.unchecked({"tick_seconds": 5}), ("tick_seconds",), validate=_valid, transaction=transaction
    )
    return None


def _workspace_apply(host: _Host, transaction: LockedRunnerTransaction) -> object:
    write = HostRecord.created(RecordKind.WORKSPACE, "ws-a", {"root": "/srv"})
    HostWorkspaceStore(host.connections, _CLOCK).apply(write, _BY, transaction=transaction)
    return None


def _subscription_apply(host: _Host, transaction: LockedRunnerTransaction) -> object:
    write = HostRecord.created(RecordKind.SUBSCRIPTION, "sub-a", {"provider": "anthropic"})
    HostSubscriptionStore(host.connections, _CLOCK).apply(write, _BY, transaction=transaction)
    return None


_WRITES: dict[str, tuple[_Write, Callable[[_Host], RunnerLockKey]]] = {
    "runner_settings.write": (_runner_write, lambda host: runner_lock(host.runner_id)),
    "runner_settings.seed": (_runner_seed, lambda host: runner_lock(host.runner_id)),
    "host_settings.write": (_host_write, lambda _: host_settings_lock()),
    "host_settings.seed": (_host_seed, lambda _: host_settings_lock()),
    "workspaces.apply": (_workspace_apply, lambda _: host_records_lock(RecordKind.WORKSPACE)),
    "subscriptions.apply": (_subscription_apply, lambda _: host_records_lock(RecordKind.SUBSCRIPTION)),
}


@pytest.mark.parametrize("write", sorted(_WRITES))
def test_an_unlocked_token_is_refused_and_writes_nothing(tmp_path: Path, write: str) -> None:
    host = _Host(tmp_path)
    before = host.written()

    with host.transactions().begin() as unit, pytest.raises(TransactionMisuse):
        _WRITES[write][0](host, cast(LockedRunnerTransaction, unit))

    assert host.written() == before


@pytest.mark.parametrize("write", sorted(_WRITES))
def test_a_token_locking_another_key_is_refused_and_writes_nothing(tmp_path: Path, write: str) -> None:
    host = _Host(tmp_path)
    before = host.written()

    with host.transactions().begin() as unit:
        locked = unit.lock_set(keys=[_OTHER])
        with pytest.raises(TransactionMisuse):
            _WRITES[write][0](host, locked)

    assert host.written() == before


@pytest.mark.parametrize("write", sorted(_WRITES))
def test_a_token_locking_its_own_key_commits(tmp_path: Path, write: str) -> None:
    host = _Host(tmp_path)
    call, key = _WRITES[write]
    before = host.written()

    with host.transactions().begin() as unit:
        call(host, unit.lock_set(keys=[key(host)]))

    assert host.written() != before
    assert (key(host).namespace.value, key(host).key) in host.lock_rows()


@pytest.mark.parametrize("write", sorted(_WRITES))
def test_an_offline_unit_commits_without_a_lock_row(tmp_path: Path, write: str) -> None:
    host = _Host(tmp_path)
    before = host.written()

    with host.offline().begin() as unit:
        _WRITES[write][0](host, unit)

    assert host.written() != before
    assert host.lock_rows() == set()


@pytest.mark.parametrize("write", ["runner_settings.write", "runner_settings.seed"])
def test_a_runner_with_no_identity_is_refused_and_nothing_is_written(tmp_path: Path, write: str) -> None:
    host = _Host(tmp_path, identified=False)
    before = host.written()

    with (
        pytest.raises(ValueError, match="retained runner identity"),
        host.transactions().begin() as unit,
    ):
        _WRITES[write][0](host, unit.lock_set(keys=[runner_lock(host.runner_id)]))

    assert host.written() == before


def test_a_first_host_settings_write_with_no_record_row_commits_at_revision_one(tmp_path: Path) -> None:
    host = _Host(tmp_path)
    assert host.count("host_settings") == 0

    with host.transactions().begin() as unit:
        _host_write(host, unit.lock_set(keys=[host_settings_lock()]))

    assert HostSettingsStore(host.connections, _CLOCK).revision() == 1


def test_a_committed_apply_leaves_the_lock_rows_of_every_record_it_states(tmp_path: Path) -> None:
    host = _Host(tmp_path)
    runners = {runner_id: host.bound(runner_id) for runner_id in ("rn_a", "rn_b")}
    for connections in runners.values():
        host.identify(connections)
    settings = HostSettingsStore(host.connections, _CLOCK)
    application = HostSettingsApplication(
        HostSettingsRecords(
            settings,
            HostWorkspaceStore(host.connections, _CLOCK),
            HostSubscriptionStore(host.connections, _CLOCK),
            _Served({runner_id: RunnerSettingsStore(conns, _CLOCK) for runner_id, conns in runners.items()}),
        ),
        host.transactions(),
        host.transactions(),
        _AdmitAll(),
        HOST_REGISTRY,
        _CLOCK,
        mark_images(),
    )

    application.apply({"tick_seconds": 5, "runner": [{"id": "rn_a"}, {"id": "rn_b"}]}, actor="ada", dry_run=False)

    assert settings.revision() == 1
    assert host.lock_rows() == {
        ("host_settings", ""),
        ("host_records", "workspace"),
        ("host_records", "subscription"),
        ("runner", "rn_a"),
        ("runner", "rn_b"),
    }


class _Served:
    def __init__(self, records: Mapping[str, IWriteRunnerSettings]) -> None:
        self._records = records

    def records(self) -> Mapping[str, IWriteRunnerSettings]:
        return self._records


class _AdmitAll:
    def host(self, entries: Mapping[str, Entry], records: HostRecordsSnapshot) -> Mapping[str, str]:
        return {}

    def record(
        self, kind: RecordKind, candidate: HostRecord, entries: Mapping[str, Entry], records: HostRecordsSnapshot
    ) -> Mapping[str, str]:
        return {}

    def runner(
        self,
        runner_id: str,
        entries: Mapping[str, Entry],
        *,
        host_entries: Mapping[str, Entry],
        records: HostRecordsSnapshot,
    ) -> Mapping[str, str] | None:
        return {}
