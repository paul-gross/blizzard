"""The runner's and the host's settings stores seed through one loop and answer it alike."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

import pytest

from blizzard.foundation.clock import FixedClock
from blizzard.foundation.config_keys import ConfigView
from blizzard.foundation.settings_record.refusals import SettingsInvalid
from blizzard.foundation.settings_record.vocabulary import SEED, Change, Entry
from blizzard.runner.hub.identity import RunnerIdentity
from blizzard.runner.store.internal.host_settings_store import HostSettingsStore
from blizzard.runner.store.internal.identity_store import RunnerIdentityStore
from blizzard.runner.store.internal.settings_store import RunnerSettingsStore
from tests.support.runner_fakes import make_store

_NOW = datetime(2026, 11, 1, tzinfo=UTC)
_KEYS = ("a", "b", "c", "missing")

_Store = RunnerSettingsStore | HostSettingsStore


def _valid(entries: Mapping[str, Entry]) -> Mapping[str, str]:
    return {}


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
    settings.seed(ConfigView.unchecked({"a": 1, "b": 2}), _KEYS, validate=_valid)

    assert settings.snapshot().entries == {"a": Entry(1), "b": Entry(2)}
    assert [
        (c.revision, c.op, c.door, c.actor, c.apply_id, [f.key for f in c.diff]) for c in settings.changes(limit=5)
    ] == [(2, "seed", SEED, SEED, None, ["b"]), (1, "seed", SEED, SEED, None, ["a"])]


def test_a_later_seed_leaves_held_entries_and_unsets_alone(settings: _Store) -> None:
    settings.seed(ConfigView.unchecked({"a": 1, "c": 3}), _KEYS, validate=_valid)
    settings.write(Change("edit", unsets=frozenset({"a"})), if_match=2, validate=_valid, door="cli", actor="test")

    settings.seed(ConfigView.unchecked({"a": 8, "b": 2, "c": 9}), _KEYS, validate=_valid)

    assert settings.snapshot().entries == {"a": Entry(None, at_default=True), "b": Entry(2), "c": Entry(3)}
    assert settings.snapshot().revision == 4


def test_a_seed_is_judged_on_its_whole_result(settings: _Store) -> None:
    def together(entries: Mapping[str, Entry]) -> Mapping[str, str]:
        return {} if {"a", "b"} <= entries.keys() else {"a": "needs b"}

    settings.seed(ConfigView.unchecked({"a": 1, "b": 2}), _KEYS, validate=together)

    assert settings.snapshot().entries == {"a": Entry(1), "b": Entry(2)}


def test_a_refused_seed_writes_nothing(settings: _Store) -> None:
    def refuses_b(entries: Mapping[str, Entry]) -> Mapping[str, str]:
        return {"b": "bad"} if "b" in entries else {}

    with pytest.raises(SettingsInvalid):
        settings.seed(ConfigView.unchecked({"a": 1, "b": 2}), _KEYS, validate=refuses_b)

    assert (settings.snapshot().revision, settings.snapshot().entries) == (0, {})
    assert settings.changes(limit=5) == ()


def test_the_runner_seed_skips_both_spellings_once_either_is_held(tmp_path: Path) -> None:
    base = make_store(f"sqlite:///{tmp_path / 'aliases.db'}")
    RunnerIdentityStore(base.connections).record_runner_identity(
        RunnerIdentity(base.connections.bound_runner_id(), "one", _NOW)
    )
    settings = RunnerSettingsStore(base.connections, FixedClock(_NOW))
    settings.seed(ConfigView.unchecked({"old": 1}), ("old",), validate=_valid)

    settings.seed(
        ConfigView.unchecked({"new": 2, "b": 3}), ("new", "old", "b"), validate=_valid, aliases={"old": "new"}
    )

    assert settings.snapshot().entries == {"old": Entry(1), "b": Entry(3)}
