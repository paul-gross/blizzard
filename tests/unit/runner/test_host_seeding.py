"""What a host's seed source carries, warns and refuses, by value, and the order the host settings seeder writes in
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
from blizzard.runner.config_keys import HOST_REGISTRY
from blizzard.runner.host_config import HostConfig
from blizzard.runner.host_seeding import HostSeedSource, HostSettingsSeeder, SeedRefused, host_seed_source
from blizzard.runner.host_settings_reader import HostSettingsReader
from blizzard.runner.settings.keys import host_keys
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


def _source(
    config: HostConfig, *, held: Mapping[str, Entry] | None = None, environ: Mapping[str, str] | None = None
) -> HostSeedSource:
    return host_seed_source(config, held or {}, tuple(host_keys(HOST_REGISTRY)), environ or {})


def _profiled(config: HostConfig) -> HostConfig:
    return replace(config, tool_path_prepend=("/opt/tools",), tool_env_passthrough=("SSH_AUTH_SOCK",))


_VARIABLE = "BZ_RUNNER_TICK_SECONDS"


def test_a_file_stating_neither_tick_nor_profile_adds_neither(tmp_path: Path) -> None:
    source = _source(_config(tmp_path))

    assert source.warning is None
    assert "tick_seconds" not in source.table
    assert "tools" not in source.table


def test_the_variable_is_seeded_where_neither_the_store_nor_the_file_states_a_tick(tmp_path: Path) -> None:
    source = _source(_config(tmp_path), environ={_VARIABLE: "0.5"})

    assert source.table["tick_seconds"] == 0.5
    assert source.warning is not None and "seeded as tick_seconds = 0.5" in source.warning


def test_the_files_tick_is_seeded_over_the_variable(tmp_path: Path) -> None:
    source = _source(_config(tmp_path, "tick_seconds = 2"), environ={_VARIABLE: "9"})

    assert source.table["tick_seconds"] == 2
    assert source.warning is not None and "the host file states tick_seconds" in source.warning


def test_the_stores_tick_leaves_the_variable_unseeded(tmp_path: Path) -> None:
    source = _source(_config(tmp_path), held={"tick_seconds": Entry(4)}, environ={_VARIABLE: "9"})

    assert "tick_seconds" not in source.table
    assert source.warning is not None and "the store holds tick_seconds" in source.warning


def test_a_variable_that_is_no_number_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SeedRefused, match=f"^{_VARIABLE} is not a number of seconds: "):
        _source(_config(tmp_path), environ={_VARIABLE: "soon"})


def test_a_file_with_no_tools_takes_the_runners_profile(tmp_path: Path) -> None:
    source = _source(_profiled(_config(tmp_path)))

    assert source.table["tools"] == {"path_prepend": ["/opt/tools"], "env_passthrough": ["SSH_AUTH_SOCK"]}


def test_a_files_tools_table_stands_as_stated(tmp_path: Path) -> None:
    source = _source(_profiled(_config(tmp_path, '[tools]\nenv_passthrough = ["HOME"]')))

    assert source.table["tools"] == {"env_passthrough": ["HOME"]}


def test_disagreeing_runners_are_refused_while_the_store_holds_no_tools_entry(tmp_path: Path) -> None:
    with pytest.raises(SeedRefused) as refused:
        _source(replace(_config(tmp_path), tool_profile_conflict="runners disagree"))

    assert refused.value.message == "runners disagree"


def test_a_stored_tools_entry_passes_disagreeing_runners_and_takes_no_profile(tmp_path: Path) -> None:
    config = replace(_profiled(_config(tmp_path)), tool_profile_conflict="runners disagree")

    source = _source(config, held={"tools.env_passthrough": Entry(["HOME"])})

    assert "tools" not in source.table


def test_the_seeder_writes_the_record_then_the_records(tmp_path: Path) -> None:
    host = _Host(_config(tmp_path), environ={_VARIABLE: "0.5"})

    seeded = host.seeder.seed()

    assert host.calls == ["settings", "records"]
    assert host.settings.seeded["tick_seconds"] == 0.5
    assert seeded.warning is not None and "seeded as tick_seconds = 0.5" in seeded.warning


@pytest.mark.parametrize("refusal", [SettingsInvalid({"tick_seconds": "too small"}), ValueError("unreadable")])
def test_a_write_the_store_refuses_is_the_seeds_refusal(tmp_path: Path, refusal: Exception) -> None:
    host = _Host(_config(tmp_path), refusal=refusal)

    with pytest.raises(SeedRefused) as refused:
        host.seeder.seed()

    assert refused.value.message == str(refusal)
    assert host.calls == ["settings"]
