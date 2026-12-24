"""A runner's settings rows name its own file entry, and an apply judges it against what the host then serves."""

from __future__ import annotations

from collections.abc import Generator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest

from tests.support.marks import mark_images
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.config_keys import Lifetime
from winter_fleet.foundation.settings_record.validator import Validate
from winter_fleet.foundation.settings_record.vocabulary import Change, FieldChange
from winter_fleet.runner.config_keys import HOST_REGISTRY
from winter_fleet.runner.host_config import HostConfig, RunnerEntry
from winter_fleet.runner.host_records.model import HostRecord
from winter_fleet.runner.host_records.ports import IWriteHostSubscriptionRecords, IWriteHostWorkspaceRecords
from winter_fleet.runner.host_settings_reader import HostSettingsReader
from winter_fleet.runner.settings.apply import ApplyRefusal
from winter_fleet.runner.settings.authoring import HostSettingsApplication, HostSettingsRecords
from winter_fleet.runner.settings.ports import (
    IHeldSettingsRecords,
    IReadHostSettings,
    IWriteHostSettings,
    SettingsSnapshot,
)
from winter_fleet.runner.settings_reader import HostApplyJudge, RunnerEntriesJudge
from winter_fleet.runner.transactions import IHostTransactions, IRunnerReadUnits, RunnerLockKey


def test_the_judge_shows_its_entrys_identity_beside_the_immutable_keys(tmp_path: Path) -> None:
    judge = RunnerEntriesJudge(HostConfig(root=tmp_path, db_url="sqlite://"), RunnerEntry(name="held", id="runner-1"))

    settings = judge.effective(SettingsSnapshot(1, {}))

    assert (settings["id"].lifetime, settings["id"].identity_value) == (Lifetime.IMMUTABLE, "runner-1")
    assert settings["name"].identity_value == "held"


class _Unit:
    """A unit that commits nothing: it declares its locks and is handed to each read and write."""

    def lock_set(self, *, keys: Sequence[RunnerLockKey] = (), leases: Sequence[str] = ()) -> _Unit:
        return self

    @property
    def locked(self) -> bool:
        return True


class _Units:
    @contextmanager
    def begin(self) -> Generator[_Unit]:
        yield _Unit()

    @contextmanager
    def read(self) -> Generator[_Unit]:
        yield _Unit()


class _Records:
    def records(self, *, retired: bool = False, transaction: object = None) -> tuple[HostRecord, ...]:
        return ()


class _Host:
    def snapshot(self, *, transaction: object = None) -> SettingsSnapshot:
        return SettingsSnapshot(1, {})


class _WithdrawingRunner:
    """Read as the apply's unit reads it, then withdraws every runner before its write is judged."""

    def __init__(self, served: dict[str, RunnerEntry]) -> None:
        self._served = served

    def snapshot(self, *, transaction: object = None) -> SettingsSnapshot:
        return SettingsSnapshot(1, {})

    def write(self, change: Change, *, validate: Validate, **_: object) -> tuple[FieldChange, ...]:
        self._served.clear()
        validate({})
        return ()


class _Served:
    def __init__(self, records: dict[str, _WithdrawingRunner]) -> None:
        self._records = records

    def records(self) -> dict[str, _WithdrawingRunner]:
        return self._records


def test_a_runner_withdrawn_before_it_is_judged_is_refused_by_name(tmp_path: Path) -> None:
    served = {"runner-1": RunnerEntry(name="held", id="runner-1")}
    host = HostSettingsReader(HostConfig(root=tmp_path, db_url="sqlite://"), cast(IReadHostSettings, object()))
    records = HostSettingsRecords(
        cast(IWriteHostSettings, _Host()),
        cast(IWriteHostWorkspaceRecords, _Records()),
        cast(IWriteHostSubscriptionRecords, _Records()),
        cast(IHeldSettingsRecords, _Served({"runner-1": _WithdrawingRunner(served)})),
    )
    application = HostSettingsApplication(
        records,
        cast(IHostTransactions, _Units()),
        cast(IRunnerReadUnits, _Units()),
        HostApplyJudge(host, lambda: served),
        HOST_REGISTRY,
        FixedClock(datetime(2026, 1, 1, tzinfo=UTC)),
        mark_images(),
    )

    with pytest.raises(ApplyRefusal) as refused:
        application.apply({"runner": [{"id": "runner-1", "agents": 3}]}, actor="test", dry_run=False)

    assert (refused.value.code, refused.value.key) == ("runner_unknown", "id")
    assert (refused.value.record_kind, refused.value.record_key) == ("runner", "runner-1")
