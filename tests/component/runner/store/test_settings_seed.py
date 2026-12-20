"""The runner's and the host's settings stores seed through one loop and answer it alike."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from tests.support.runner_fakes import make_store
from tests.support.runner_units import host_settings_unit, runner_settings_unit
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.config_keys import ConfigView
from winter_fleet.foundation.settings_record.refusals import SettingsInvalid
from winter_fleet.foundation.settings_record.vocabulary import SEED, Change, Entry, FieldChange
from winter_fleet.runner.hub.identity import RunnerIdentity
from winter_fleet.runner.store.internal.host_settings_store import HostSettingsStore
from winter_fleet.runner.store.internal.identity_store import RunnerIdentityStore
from winter_fleet.runner.store.internal.settings_store import RunnerSettingsStore
from winter_fleet.runner.transactions import LockedRunnerTransaction

_NOW = datetime(2026, 11, 1, tzinfo=UTC)
_KEYS = ("a", "b", "c", "missing")

_Store = RunnerSettingsStore | HostSettingsStore


def _valid(entries: Mapping[str, Entry]) -> Mapping[str, str]:
    return {}


def _unit(settings: _Store) -> AbstractContextManager[LockedRunnerTransaction]:
    return host_settings_unit(settings) if isinstance(settings, HostSettingsStore) else runner_settings_unit(settings)


def _seed(settings: _Store, file: ConfigView, keys: Sequence[str], **kwargs: Any) -> None:
    with _unit(settings) as transaction:
        settings.seed(file, keys, **kwargs, transaction=transaction)


def _write(settings: _Store, change: Change, **kwargs: Any) -> tuple[FieldChange, ...]:
    with _unit(settings) as transaction:
        return settings.write(change, **kwargs, transaction=transaction)


@pytest.fixture(params=["runner", "host"])
def settings(request: pytest.FixtureRequest, tmp_path: Path) -> _Store:
    base = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    if request.param == "host":
        return HostSettingsStore(base.connections, FixedClock(_NOW))
    RunnerIdentityStore(base.connections).record_runner_identity(
        RunnerIdentity(base.connections.bound_runner_id(), "one", _NOW)
    )
    return RunnerSettingsStore(base.connections, FixedClock(_NOW))


def test_a_seed_writes_one_audited_revision_per_stated_key(settings: _Store) -> None:
    _seed(settings, ConfigView.unchecked({"a": 1, "b": 2}), _KEYS, validate=_valid)

    assert settings.snapshot().entries == {"a": Entry(1), "b": Entry(2)}
    assert [
        (c.revision, c.op, c.door, c.actor, c.apply_id, [f.key for f in c.diff]) for c in settings.changes(limit=5)
    ] == [(2, "seed", SEED, SEED, None, ["b"]), (1, "seed", SEED, SEED, None, ["a"])]


def test_a_later_seed_leaves_held_entries_and_unsets_alone(settings: _Store) -> None:
    _seed(settings, ConfigView.unchecked({"a": 1, "c": 3}), _KEYS, validate=_valid)
    _write(settings, Change("edit", unsets=frozenset({"a"})), if_match=2, validate=_valid, door="cli", actor="test")

    _seed(settings, ConfigView.unchecked({"a": 8, "b": 2, "c": 9}), _KEYS, validate=_valid)

    assert settings.snapshot().entries == {"a": Entry(None, at_default=True), "b": Entry(2), "c": Entry(3)}
    assert settings.snapshot().revision == 4


def test_a_seed_is_judged_on_its_whole_result(settings: _Store) -> None:
    def together(entries: Mapping[str, Entry]) -> Mapping[str, str]:
        return {} if {"a", "b"} <= entries.keys() else {"a": "needs b"}

    _seed(settings, ConfigView.unchecked({"a": 1, "b": 2}), _KEYS, validate=together)

    assert settings.snapshot().entries == {"a": Entry(1), "b": Entry(2)}


def test_a_refused_seed_writes_nothing(settings: _Store) -> None:
    def refuses_b(entries: Mapping[str, Entry]) -> Mapping[str, str]:
        return {"b": "bad"} if "b" in entries else {}

    with pytest.raises(SettingsInvalid):
        _seed(settings, ConfigView.unchecked({"a": 1, "b": 2}), _KEYS, validate=refuses_b)

    assert (settings.snapshot().revision, settings.snapshot().entries) == (0, {})
    assert settings.changes(limit=5) == ()


def test_the_runner_seed_skips_both_spellings_once_either_is_held(tmp_path: Path) -> None:
    base = make_store(f"sqlite:///{tmp_path / 'aliases.db'}")
    RunnerIdentityStore(base.connections).record_runner_identity(
        RunnerIdentity(base.connections.bound_runner_id(), "one", _NOW)
    )
    settings = RunnerSettingsStore(base.connections, FixedClock(_NOW))
    _seed(settings, ConfigView.unchecked({"old": 1}), ("old",), validate=_valid)

    _seed(
        settings, ConfigView.unchecked({"new": 2, "b": 3}), ("new", "old", "b"), validate=_valid, aliases={"old": "new"}
    )

    assert settings.snapshot().entries == {"old": Entry(1), "b": Entry(3)}
