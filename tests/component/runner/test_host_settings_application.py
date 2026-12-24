"""The host settings document's apply and export over the real store: an apply writing the host record and two
runners' records commits or rolls back whole on one host unit, and an export reads every record on one read unit."""

from __future__ import annotations

from collections.abc import Generator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from tests.support.marks import mark_images
from tests.support.runner_fakes import make_store, runner_store_errors
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.host_record_kind import RecordKind
from winter_fleet.foundation.settings_record.vocabulary import Entry
from winter_fleet.runner.config_keys import HOST_REGISTRY
from winter_fleet.runner.host_records.model import HostRecord, HostRecordsSnapshot
from winter_fleet.runner.hub.identity import RunnerIdentity
from winter_fleet.runner.settings.apply import ApplyInvalid
from winter_fleet.runner.settings.authoring import HostSettingsApplication, HostSettingsRecords
from winter_fleet.runner.settings.ports import IWriteRunnerSettings
from winter_fleet.runner.store.internal.host_lock_store import HostLockStore
from winter_fleet.runner.store.internal.host_record_store import HostSubscriptionStore, HostWorkspaceStore
from winter_fleet.runner.store.internal.host_settings_store import HostSettingsStore
from winter_fleet.runner.store.internal.identity_store import RunnerIdentityStore
from winter_fleet.runner.store.internal.settings_store import RunnerSettingsStore
from winter_fleet.runner.store.internal.transactions import RunnerTransactions
from winter_fleet.runner.store.scoped import RunnerStoreConnections
from winter_fleet.runner.transactions import RunnerReadTransaction

_AT = datetime(2026, 12, 1, tzinfo=UTC)
_CLOCK = FixedClock(_AT)
_RUNNERS = ("rn_a", "rn_b")
_DOCUMENT: dict[str, object] = {
    "tick_seconds": 7,
    "runner": [{"id": "rn_a", "agents": 2}, {"id": "rn_b", "agents": 3}],
}


class _Judge:
    """Admits every write but the runner records ``refused`` names."""

    def __init__(self, refused: frozenset[str] = frozenset()) -> None:
        self.refused = refused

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
        return {"agents": "refused"} if runner_id in self.refused else {}


class _Served:
    def __init__(self, records: Mapping[str, IWriteRunnerSettings]) -> None:
        self._records = records

    def records(self) -> Mapping[str, IWriteRunnerSettings]:
        return self._records


class _CountingReads:
    """The host's read units, each one it opens kept."""

    def __init__(self, transactions: RunnerTransactions) -> None:
        self._transactions = transactions
        self.opened: list[RunnerReadTransaction] = []

    @contextmanager
    def read(self) -> Generator[RunnerReadTransaction]:
        with self._transactions.read() as transaction:
            self.opened.append(transaction)
            yield transaction


class _Host:
    def __init__(self, tmp_path: Path, judge: _Judge) -> None:
        store = make_store(f"sqlite:///{tmp_path / 'host.db'}")
        self.engine = store.engine
        connections = store.connections
        self.settings = HostSettingsStore(connections, _CLOCK)
        self.workspaces = HostWorkspaceStore(connections, _CLOCK)
        self.subscriptions = HostSubscriptionStore(connections, _CLOCK)
        self.runners: dict[str, RunnerSettingsStore] = {}
        for runner_id in _RUNNERS:
            bound = RunnerStoreConnections(store.engine, runner_store_errors(), runner_id)
            RunnerIdentityStore(bound).record_runner_identity(RunnerIdentity(runner_id, runner_id, _AT))
            self.runners[runner_id] = RunnerSettingsStore(bound, _CLOCK)
        transactions = RunnerTransactions(connections, HostLockStore())
        self.reads = _CountingReads(transactions)
        self.application = HostSettingsApplication(
            HostSettingsRecords(self.settings, self.workspaces, self.subscriptions, _Served(self.runners)),
            transactions,
            self.reads,
            judge,
            HOST_REGISTRY,
            _CLOCK,
            mark_images(),
        )

    def state(self) -> tuple[object, ...]:
        """Every revision and change row the document can move."""
        with self.engine.connect() as conn:
            changes = conn.execute(sa.text("SELECT count(*) FROM host_setting_changes")).scalar_one()
            runner_changes = conn.execute(sa.text("SELECT count(*) FROM runner_setting_changes")).scalar_one()
        return (
            self.settings.snapshot(),
            *(store.snapshot() for store in self.runners.values()),
            changes,
            runner_changes,
        )


def test_an_apply_writing_the_host_and_two_runners_commits_every_record_on_one_apply(tmp_path: Path) -> None:
    host = _Host(tmp_path, _Judge())

    apply_id, plan = host.application.apply(_DOCUMENT, actor="ada", dry_run=False)

    assert apply_id is not None and plan.writes()
    assert host.settings.snapshot().entries["tick_seconds"] == Entry(7)
    assert host.runners["rn_a"].snapshot().entries["agents"] == Entry(2)
    assert host.runners["rn_b"].snapshot().entries["agents"] == Entry(3)
    rows = [
        *host.settings.changes(limit=10),
        *(change for store in host.runners.values() for change in store.changes(limit=10)),
    ]
    assert {(row.door, row.apply_id) for row in rows} == {("apply", apply_id)}
    assert len(rows) == 3


def test_an_apply_whose_last_runner_write_is_refused_rolls_back_the_host_and_first_runner(tmp_path: Path) -> None:
    host = _Host(tmp_path, _Judge(refused=frozenset({"rn_b"})))
    before = host.state()

    with pytest.raises(ApplyInvalid) as refused:
        host.application.apply(_DOCUMENT, actor="ada", dry_run=False)

    assert (refused.value.record_kind, refused.value.record_key) == ("runner", "rn_b")
    assert host.state() == before


def test_a_dry_run_of_the_host_and_two_runners_answers_its_plan_and_rolls_back_whole(tmp_path: Path) -> None:
    host = _Host(tmp_path, _Judge())
    before = host.state()

    apply_id, plan = host.application.apply(_DOCUMENT, actor="ada", dry_run=True)

    assert apply_id is None
    assert [(outcome.kind, outcome.key, outcome.op) for outcome in plan.outcomes] == [
        ("host", "tick_seconds", "edit"),
        ("runner", "rn_a", "edit"),
        ("runner", "rn_b", "edit"),
    ]
    assert host.state() == before


def test_an_export_reads_the_host_and_every_runner_record_on_one_read_unit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = _Host(tmp_path, _Judge())
    host.application.apply(_DOCUMENT, actor="ada", dry_run=False)
    seen: list[tuple[str, object]] = []
    for name, reader, method in (
        ("host", host.settings, "snapshot"),
        ("workspaces", host.workspaces, "records"),
        ("subscriptions", host.subscriptions, "records"),
        *((runner_id, store, "snapshot") for runner_id, store in host.runners.items()),
    ):
        original = getattr(reader, method)

        def spy(*args: Any, name: str = name, original: Any = original, **kwargs: Any) -> Any:
            seen.append((name, kwargs.get("transaction")))
            return original(*args, **kwargs)

        monkeypatch.setattr(reader, method, spy)

    document = host.application.export()

    assert len(host.reads.opened) == 1
    assert sorted(name for name, _ in seen) == sorted(["host", "workspaces", "subscriptions", *_RUNNERS])
    assert {id(transaction) for _, transaction in seen} == {id(host.reads.opened[0])}
    assert document["tick_seconds"] == 7
    assert document["runner"] == [{"id": "rn_a", "agents": 2}, {"id": "rn_b", "agents": 3}]
