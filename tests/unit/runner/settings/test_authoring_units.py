"""A runner settings edit, a runner settings seed and a host settings edit each run on their own unit locking exactly
the record's key, and the host edit wakes the drivers only once its unit has closed."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import cast

from tests.support.fake_runner_transactions import FakeRunnerTransactions
from tests.support.marks import mark_images
from winter_fleet.foundation.config_keys import ConfigView
from winter_fleet.foundation.settings_record.validator import Validate
from winter_fleet.foundation.settings_record.vocabulary import Change, Entry, FieldChange
from winter_fleet.runner.config_keys import HOST_REGISTRY
from winter_fleet.runner.settings.authoring import HostSettingsAuthoring, RunnerSettingsAuthoring
from winter_fleet.runner.settings.ports import IWriteHostSettings, IWriteRunnerSettings
from winter_fleet.runner.settings.seed import RunnerSettingsSeed
from winter_fleet.runner.transactions import LockedRunnerTransaction, host_settings_lock, runner_lock


def _valid(entries: Mapping[str, Entry]) -> Mapping[str, str]:
    return {}


@dataclass
class _Store:
    """A settings store recording the unit each write and seed ran on, moving ``moves`` on each write."""

    moves: tuple[FieldChange, ...] = ()
    on: list[LockedRunnerTransaction] = field(default_factory=list[LockedRunnerTransaction])

    def write(self, change: Change, *, transaction: LockedRunnerTransaction, **_: object) -> tuple[FieldChange, ...]:
        self.on.append(transaction)
        return self.moves

    def seed(
        self,
        file: ConfigView,
        keys: Sequence[str],
        *,
        validate: Validate,
        transaction: LockedRunnerTransaction,
        **_: object,
    ) -> None:
        self.on.append(transaction)


@dataclass
class _Drivers:
    transactions: FakeRunnerTransactions
    open_at_wake: list[bool] = field(default_factory=list[bool])

    def wake(self) -> None:
        self.open_at_wake.extend(unit.open for unit in self.transactions.units)


@dataclass
class _Reader:
    def validate(self, entries: Mapping[str, Entry]) -> Mapping[str, str]:
        return {}


def test_a_runner_edit_runs_on_a_unit_locking_its_runner() -> None:
    store, transactions = _Store(), FakeRunnerTransactions()
    authoring = RunnerSettingsAuthoring(
        _Reader(), cast(IWriteRunnerSettings, store), HOST_REGISTRY, transactions.as_port(), "rn_1", mark_images()
    )

    authoring.edit({"agents": 2}, frozenset(), if_match=0, door="api", actor="test")

    assert transactions.locked_keys == [[runner_lock("rn_1")]]
    assert store.on == transactions.units


def test_a_runner_seed_runs_on_a_unit_locking_its_runner() -> None:
    store, transactions = _Store(), FakeRunnerTransactions()
    seed = RunnerSettingsSeed(
        cast(IWriteRunnerSettings, store),
        ConfigView.unchecked({"agents": 2}),
        ("agents",),
        {},
        transactions.as_port(),
        "rn_1",
        validate=_valid,
    )

    seed.run()

    assert transactions.locked_keys == [[runner_lock("rn_1")]]
    assert store.on == transactions.units


def test_a_host_edit_locks_the_host_settings_key_and_wakes_the_drivers_after_its_unit_closes() -> None:
    store = _Store(moves=(FieldChange("tick_seconds", None, Entry(5)),))
    transactions = FakeRunnerTransactions()
    drivers = _Drivers(transactions)
    authoring = HostSettingsAuthoring(
        _Reader(),
        cast(IWriteHostSettings, store),
        HOST_REGISTRY,
        transactions.as_port(),
        mark_images(),
        drivers=drivers,
    )

    authoring.edit({"tick_seconds": 5}, frozenset(), if_match=0, door="api", actor="test")

    assert transactions.locked_keys == [[host_settings_lock()]]
    assert store.on == transactions.units
    assert drivers.open_at_wake == [False]
