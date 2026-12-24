"""A host's start seeds its record from its file once, and the store's entries stand from then on (unit tier)."""

from __future__ import annotations

from pathlib import Path
from typing import cast

import click
import pytest

from tests.support.config_inputs import FLAG_REGISTRY, STRICT
from tests.support.host_files import write_minimal_host
from tests.support.host_seed import seed_host
from tests.support.marks import mark_images
from tests.support.runner_fakes import make_store
from tests.support.runner_units import transactions_over
from winter_fleet.foundation.clock import SystemClock
from winter_fleet.foundation.settings_record.vocabulary import Entry
from winter_fleet.runner.cli import runtime
from winter_fleet.runner.config import DEFAULT_TICK_SECONDS
from winter_fleet.runner.config_keys import HOST_REGISTRY
from winter_fleet.runner.host_config import HostConfig
from winter_fleet.runner.host_seeding import HostSettingsSeeder, SeedRefused
from winter_fleet.runner.host_settings_reader import HostSettingsReader
from winter_fleet.runner.settings.authoring import HostSettingsAuthoring
from winter_fleet.runner.store.internal.host_settings_store import HostSettingsStore


def _host(tmp_path: Path, top: str = "", *, runner: str = "") -> tuple[HostConfig, HostSettingsStore]:
    url = f"sqlite:///{tmp_path / 'runner.db'}"
    write_minimal_host(tmp_path, top=f'db_url = "{url}"\n{top}', runner=runner)
    store = make_store(url)
    return _load(tmp_path), HostSettingsStore(store.connections, SystemClock())


def _load(root: Path) -> HostConfig:
    return HostConfig.load(root, flag_registry=FLAG_REGISTRY, strict=STRICT, defer_tool_agreement=True)


def _entries(store: HostSettingsStore) -> dict[str, Entry]:
    return dict(store.snapshot().entries)


def test_the_default_stands_and_nothing_is_written_where_none_states_one(tmp_path: Path) -> None:
    config, store = _host(tmp_path)

    effective = seed_host(config, {}, clock=SystemClock())

    assert store.snapshot().revision == 0
    assert "tick_seconds" not in _entries(store)
    assert effective.tick_seconds is None
    assert DEFAULT_TICK_SECONDS == 30.0


def test_a_set_tick_variable_seeds_nothing_and_the_default_stands(tmp_path: Path) -> None:
    config, store = _host(tmp_path)

    effective = seed_host(config, {"BZ_RUNNER_TICK_SECONDS": "9"}, clock=SystemClock())

    assert "tick_seconds" not in _entries(store)
    assert effective.tick_seconds is None


def test_a_set_tick_variable_leaves_the_files_tick_in_force(tmp_path: Path) -> None:
    config, store = _host(tmp_path, "tick_seconds = 2")

    effective = seed_host(config, {"BZ_RUNNER_TICK_SECONDS": "9"}, clock=SystemClock())

    assert _entries(store)["tick_seconds"] == Entry(2)
    assert effective.tick_seconds == 2.0


def test_the_stores_entry_wins_and_an_edited_seeded_key_in_the_file_changes_nothing(tmp_path: Path) -> None:
    config, store = _host(tmp_path, "tick_seconds = 2\n[transcripts]\nship = false")
    seed_host(config, {}, clock=SystemClock())
    revision = store.snapshot().revision

    write_minimal_host(
        tmp_path, top=f'db_url = "{config.db_url}"\ntick_seconds = 3\n[transcripts]\nship = true', runner=""
    )
    effective = seed_host(_load(tmp_path), {"BZ_RUNNER_TICK_SECONDS": "9"}, clock=SystemClock())

    assert store.snapshot().revision == revision
    assert effective.tick_seconds == 2.0
    assert effective.transcripts.ship is False


def test_an_unset_survives_a_restart_against_a_file_stating_the_key(tmp_path: Path) -> None:
    config, store = _host(tmp_path, "tick_seconds = 2")
    seed_host(config, {}, clock=SystemClock())
    reader = HostSettingsReader(config, store)
    HostSettingsAuthoring(reader, store, HOST_REGISTRY, transactions_over(store), mark_images()).edit(
        {}, frozenset({"tick_seconds"}), if_match=store.revision(), door="cli", actor="test"
    )

    effective = seed_host(_load(tmp_path), {"BZ_RUNNER_TICK_SECONDS": "9"}, clock=SystemClock())

    assert _entries(store)["tick_seconds"] == Entry(None, at_default=True)
    assert effective.tick_seconds is None


def test_the_implicit_tool_profile_is_written_under_its_dotted_keys(tmp_path: Path) -> None:
    tools = tmp_path / "bin"
    tools.mkdir()
    config, store = _host(
        tmp_path, runner=f'[runner.worker]\npath_prepend = ["{tools}"]\nenv_passthrough = ["SSH_AUTH_SOCK"]'
    )

    seed_host(config, {}, clock=SystemClock())

    entries = _entries(store)
    assert entries["tools.path_prepend"] == Entry([str(tools)])
    assert entries["tools.env_passthrough"] == Entry(["SSH_AUTH_SOCK"])


class _Seeder:
    def __init__(self, outcome: HostConfig | SeedRefused) -> None:
        self.outcome = outcome

    def seed(self) -> HostConfig:
        if isinstance(self.outcome, SeedRefused):
            raise self.outcome
        return self.outcome


def test_a_refused_seed_stops_the_start_naming_the_host() -> None:
    with pytest.raises(click.ClickException) as stopped:
        runtime.seed_host(cast(HostSettingsSeeder, _Seeder(SeedRefused("runners disagree"))))

    assert stopped.value.message == "host: runners disagree"


def test_a_seed_returns_the_seeded_configuration_and_echoes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config, _ = _host(tmp_path)

    effective = runtime.seed_host(cast(HostSettingsSeeder, _Seeder(config)))

    assert effective is config
    assert capsys.readouterr().out == ""
