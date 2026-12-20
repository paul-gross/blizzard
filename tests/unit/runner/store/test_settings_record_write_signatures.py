"""Every standalone settings and record write, adapter and port alike, takes the caller's unit as a required
``transaction`` keyword with no default."""

from __future__ import annotations

import inspect
from collections.abc import Callable

import pytest

from winter_fleet.runner.host_records.ports import IWriteHostRecordRepository
from winter_fleet.runner.settings.ports import IWriteHostSettings, IWriteRunnerSettings
from winter_fleet.runner.store.internal.host_record_store import HostSubscriptionStore, HostWorkspaceStore
from winter_fleet.runner.store.internal.host_settings_store import HostSettingsStore
from winter_fleet.runner.store.internal.settings_store import RunnerSettingsStore

_WRITES: dict[str, Callable[..., object]] = {
    "RunnerSettingsStore.write": RunnerSettingsStore.write,
    "RunnerSettingsStore.seed": RunnerSettingsStore.seed,
    "HostSettingsStore.write": HostSettingsStore.write,
    "HostSettingsStore.seed": HostSettingsStore.seed,
    "HostWorkspaceStore.apply": HostWorkspaceStore.apply,
    "HostSubscriptionStore.apply": HostSubscriptionStore.apply,
    "IWriteRunnerSettings.write": IWriteRunnerSettings.write,
    "IWriteRunnerSettings.seed": IWriteRunnerSettings.seed,
    "IWriteHostSettings.write": IWriteHostSettings.write,
    "IWriteHostSettings.seed": IWriteHostSettings.seed,
    "IWriteHostRecordRepository.apply": IWriteHostRecordRepository.apply,
}


@pytest.mark.parametrize("write", sorted(_WRITES))
def test_the_write_requires_a_transaction_keyword(write: str) -> None:
    parameter = inspect.signature(_WRITES[write]).parameters["transaction"]

    assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
    assert parameter.default is inspect.Parameter.empty
