"""What the host settings seeder writes, warns and refuses, over a loaded host file and a store of plain entries
(unit tier)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from blizzard.foundation.config_keys import ConfigView
from blizzard.foundation.settings_record.refusals import SettingsInvalid
from blizzard.foundation.settings_record.validator import Validate
from blizzard.foundation.settings_record.vocabulary import Change, Door, Entry, FieldChange
from blizzard.runner.host_config import HostConfig
from blizzard.runner.host_seeding import HostSettingsSeeder, SeedRefused
from blizzard.runner.host_settings_reader import HostSettingsReader
from blizzard.runner.settings.ports import HostSettingsChange, SettingsSnapshot
from tests.support.config_inputs import FLAG_REGISTRY, STRICT
from tests.support.host_files import write_minimal_host


class _Settings:
    """The host settings store holding ``held``, recording each seed it is handed and writing none of it."""

    def __init__(self, held: Mapping[str, Entry], calls: list[str], refusal: Exception | None) -> None:
        self.held = held
        self.calls = calls
        self.refusal = refusal
        self.seeded: Mapping[str, Any] = {}

    def snapshot(self) -> SettingsSnapshot:
        return SettingsSnapshot(0, self.held)

    def revision(self) -> int:
        return 0

    def snapshot_with_provenance(self) -> tuple[SettingsSnapshot, Mapping[str, HostSettingsChange]]:
        raise NotImplementedError

    def changes(
        self, *, limit: int, before: int | None = None, record_kind: str | None = None, record_key: str | None = None
    ) -> tuple[HostSettingsChange, ...]:
        raise NotImplementedError

    def seed(self, source: ConfigView, keys: Sequence[str], *, validate: Validate) -> None:
        self.calls.append("settings")
        if self.refusal is not None:
            raise self.refusal
        self.seeded = source.body

    def write(
        self,
        change: Change,
        *,
        if_match: int | None,
        validate: Validate,
        door: Door,
        actor: str,
        apply_id: str | None = None,
    ) -> tuple[FieldChange, ...]:
        raise NotImplementedError


class _Host:
    def __init__(
        self,
        config: HostConfig,
        *,
        held: Mapping[str, Entry] | None = None,
        environ: Mapping[str, str] | None = None,
        refusal: Exception | None = None,
    ) -> None:
        self.calls: list[str] = []
        self.settings = _Settings(held or {}, self.calls, refusal)
        self.seeder = HostSettingsSeeder(
            config,
            self.settings,
            HostSettingsReader(config, self.settings),
            lambda: self.calls.append("records"),
            environ or {},
        )


def _config(root: Path, top: str = "") -> HostConfig:
    write_minimal_host(root, top=top)
    return HostConfig.load(root, flag_registry=FLAG_REGISTRY, strict=STRICT, defer_tool_agreement=True)


def _profiled(config: HostConfig) -> HostConfig:
    return replace(config, tool_path_prepend=("/opt/tools",), tool_env_passthrough=("SSH_AUTH_SOCK",))


_VARIABLE = "BZ_RUNNER_TICK_SECONDS"


def test_the_record_is_seeded_before_the_records(tmp_path: Path) -> None:
    host = _Host(_config(tmp_path))

    seeded = host.seeder.seed()

    assert host.calls == ["settings", "records"]
    assert seeded.warning is None
    assert "tick_seconds" not in host.settings.seeded
    assert "tools" not in host.settings.seeded


def test_the_variable_is_seeded_where_neither_the_store_nor_the_file_states_a_tick(tmp_path: Path) -> None:
    host = _Host(_config(tmp_path), environ={_VARIABLE: "0.5"})

    seeded = host.seeder.seed()

    assert host.settings.seeded["tick_seconds"] == 0.5
    assert seeded.warning is not None and "seeded as tick_seconds = 0.5" in seeded.warning


def test_the_files_tick_is_seeded_over_the_variable(tmp_path: Path) -> None:
    host = _Host(_config(tmp_path, "tick_seconds = 2"), environ={_VARIABLE: "9"})

    seeded = host.seeder.seed()

    assert host.settings.seeded["tick_seconds"] == 2
    assert seeded.warning is not None and "the host file states tick_seconds" in seeded.warning


def test_the_stores_tick_leaves_the_variable_unseeded(tmp_path: Path) -> None:
    host = _Host(_config(tmp_path), held={"tick_seconds": Entry(4)}, environ={_VARIABLE: "9"})

    seeded = host.seeder.seed()

    assert "tick_seconds" not in host.settings.seeded
    assert seeded.config.tick_seconds == 4.0
    assert seeded.warning is not None and "the store holds tick_seconds" in seeded.warning


def test_a_variable_that_is_no_number_is_refused_before_any_write(tmp_path: Path) -> None:
    host = _Host(_config(tmp_path), environ={_VARIABLE: "soon"})

    with pytest.raises(SeedRefused, match=f"^{_VARIABLE} is not a number of seconds: "):
        host.seeder.seed()

    assert host.calls == []


def test_a_file_with_no_tools_seeds_the_runners_profile(tmp_path: Path) -> None:
    host = _Host(_profiled(_config(tmp_path)))

    host.seeder.seed()

    assert host.settings.seeded["tools"] == {"path_prepend": ["/opt/tools"], "env_passthrough": ["SSH_AUTH_SOCK"]}


def test_a_files_tools_table_is_seeded_as_stated(tmp_path: Path) -> None:
    config = _config(tmp_path, '[tools]\nenv_passthrough = ["HOME"]')
    host = _Host(_profiled(config))

    host.seeder.seed()

    assert host.settings.seeded["tools"] == {"env_passthrough": ["HOME"]}


def test_disagreeing_runners_are_refused_while_the_store_holds_no_tools_entry(tmp_path: Path) -> None:
    host = _Host(replace(_config(tmp_path), tool_profile_conflict="runners disagree"))

    with pytest.raises(SeedRefused) as refused:
        host.seeder.seed()

    assert refused.value.message == "runners disagree"
    assert host.calls == []


def test_a_stored_tools_entry_passes_disagreeing_runners_and_seeds_no_profile(tmp_path: Path) -> None:
    config = replace(_profiled(_config(tmp_path)), tool_profile_conflict="runners disagree")
    host = _Host(config, held={"tools.env_passthrough": Entry(["HOME"])})

    host.seeder.seed()

    assert "tools" not in host.settings.seeded


@pytest.mark.parametrize("refusal", [SettingsInvalid({"tick_seconds": "too small"}), ValueError("unreadable")])
def test_a_write_the_store_refuses_is_the_seeds_refusal(tmp_path: Path, refusal: Exception) -> None:
    host = _Host(_config(tmp_path), refusal=refusal)

    with pytest.raises(SeedRefused) as refused:
        host.seeder.seed()

    assert refused.value.message == str(refusal)
    assert host.calls == ["settings"]
