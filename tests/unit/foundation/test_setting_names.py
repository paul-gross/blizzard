"""Each setting read under its Winter name and its deprecated one: absent, single, matching, conflicting."""

from __future__ import annotations

from pathlib import Path

import pytest

from winter_fleet.foundation.setting_names import (
    HUB_CONFIG_FILE,
    HUB_EGRESS_PATH_KEY,
    HUB_PORT,
    HUB_SETTINGS,
    HUB_TRACE_DEBUG,
    HUB_TRACE_SEND_CAP_MS,
    HUB_URL,
    RUNNER_HOST_TOKEN,
    RUNNER_SETTINGS,
    RUNNER_TRACE_DEBUG,
    RUNNER_TRACE_SEND_CAP_MS,
    SettingConflict,
    SettingName,
    named_secret,
    refuse_conflicts,
    resolved,
    token_setting,
)


def test_neither_name_reads_absent() -> None:
    assert HUB_URL.read({}) is None
    assert HUB_URL.source({}) is None


@pytest.mark.parametrize("name", [HUB_URL.name, HUB_URL.legacy])
def test_either_name_alone_supplies_the_value(name: str) -> None:
    assert HUB_URL.read({name: "http://hub"}) == "http://hub"
    assert HUB_URL.source({name: "http://hub"}) == name


def test_both_names_equal_read_the_value() -> None:
    assert HUB_URL.read({HUB_URL.name: "http://hub", HUB_URL.legacy: "http://hub"}) == "http://hub"


def test_both_names_disagreeing_refuse_naming_the_sources_and_never_a_value() -> None:
    with pytest.raises(SettingConflict) as raised:
        RUNNER_HOST_TOKEN.read({RUNNER_HOST_TOKEN.name: "secret-a", RUNNER_HOST_TOKEN.legacy: "secret-b"})
    message = str(raised.value)
    assert RUNNER_HOST_TOKEN.name in message and RUNNER_HOST_TOKEN.legacy in message
    assert "secret-a" not in message and "secret-b" not in message


def test_a_secret_compares_as_exact_bytes() -> None:
    with pytest.raises(SettingConflict):
        RUNNER_HOST_TOKEN.read({RUNNER_HOST_TOKEN.name: "token", RUNNER_HOST_TOKEN.legacy: "token "})


def test_a_typed_comparison_admits_equal_spellings() -> None:
    environ = {"WH_PORT": "8421", "BZ_HUB_PORT": "08421"}
    assert HUB_PORT.read(environ, same=lambda a, b: int(a) == int(b)) == "8421"


def test_resolved_carries_a_legacy_value_under_its_winter_name() -> None:
    assert resolved((HUB_URL,), {HUB_URL.legacy: "http://hub"})[HUB_URL.name] == "http://hub"


def test_refuse_conflicts_reads_only_the_roles_own_names() -> None:
    environ = {"WR_LOG_FORMAT": "json", "BZ_LOG_FORMAT": "console"}
    refuse_conflicts(HUB_SETTINGS, environ)
    with pytest.raises(SettingConflict):
        refuse_conflicts(RUNNER_SETTINGS, environ)


def test_refuse_conflicts_checks_each_runners_hub_token_pair() -> None:
    refuse_conflicts(RUNNER_SETTINGS, {"WR_HUB_TOKEN_R_ONE": "a", "BZ_HUB_TOKEN_R_ONE": "a"})
    with pytest.raises(SettingConflict, match="WR_HUB_TOKEN_R_ONE and BZ_HUB_TOKEN_R_ONE"):
        refuse_conflicts(RUNNER_SETTINGS, {"WR_HUB_TOKEN_R_ONE": "a", "BZ_HUB_TOKEN_R_ONE": "b"})


def test_a_hub_token_variable_pairs_with_its_deprecated_name() -> None:
    pair = token_setting("WR_HUB_TOKEN_R_CLAUDE")
    assert pair is not None and pair.legacy == "BZ_HUB_TOKEN_R_CLAUDE"
    assert token_setting("SOME_OTHER") is None


@pytest.mark.parametrize("configured", [HUB_EGRESS_PATH_KEY.name, HUB_EGRESS_PATH_KEY.legacy])
def test_a_default_secret_variable_named_either_way_reads_the_pair(configured: str) -> None:
    assert named_secret(configured, {HUB_EGRESS_PATH_KEY.legacy: "k"}) == "k"
    assert named_secret(configured, {HUB_EGRESS_PATH_KEY.name: "k"}) == "k"


def test_any_other_secret_variable_reads_itself_alone() -> None:
    assert named_secret("MY_SECRET", {"MY_SECRET": "v"}) == "v"


def test_a_fresh_root_reads_and_writes_the_winter_file(tmp_path: Path) -> None:
    assert HUB_CONFIG_FILE.resolve(tmp_path) == tmp_path / "winter-hub.toml"
    assert HUB_CONFIG_FILE.writable(tmp_path) == tmp_path / "winter-hub.toml"
    assert not HUB_CONFIG_FILE.present(tmp_path)


def test_a_legacy_root_keeps_its_file(tmp_path: Path) -> None:
    (tmp_path / "blizzard-hub.toml").write_text("port = 1\n")
    assert HUB_CONFIG_FILE.resolve(tmp_path) == tmp_path / "blizzard-hub.toml"
    assert HUB_CONFIG_FILE.writable(tmp_path) == tmp_path / "blizzard-hub.toml"
    assert HUB_CONFIG_FILE.present(tmp_path)


def test_identical_files_read_but_leave_no_single_writer(tmp_path: Path) -> None:
    for name in ("winter-hub.toml", "blizzard-hub.toml"):
        (tmp_path / name).write_text("port = 1\n")
    assert HUB_CONFIG_FILE.resolve(tmp_path) == tmp_path / "winter-hub.toml"
    with pytest.raises(SettingConflict) as raised:
        HUB_CONFIG_FILE.writable(tmp_path)
    message = str(raised.value)
    assert "differ" not in message
    assert str(tmp_path / "winter-hub.toml") in message and f"remove {tmp_path / 'blizzard-hub.toml'}" in message


def test_differing_files_refuse_naming_the_paths_and_never_their_text(tmp_path: Path) -> None:
    (tmp_path / "winter-hub.toml").write_text('db_url = "secret-one"\n')
    (tmp_path / "blizzard-hub.toml").write_text('db_url = "secret-two"\n')
    with pytest.raises(SettingConflict) as raised:
        HUB_CONFIG_FILE.resolve(tmp_path)
    assert "winter-hub.toml" in str(raised.value) and "secret" not in str(raised.value)


def test_a_url_compares_without_its_trailing_slash() -> None:
    assert HUB_URL.read({HUB_URL.name: "http://hub/", HUB_URL.legacy: "http://hub"}) == "http://hub/"


@pytest.mark.parametrize(
    ("setting", "new", "old"),
    [
        (RUNNER_TRACE_DEBUG, "1", "yes"),
        (HUB_TRACE_DEBUG, "true", "1"),
        (RUNNER_TRACE_SEND_CAP_MS, "0250", "250"),
        (HUB_TRACE_SEND_CAP_MS, "250", "250"),
    ],
)
def test_a_trace_setting_reads_two_spellings_of_one_value_as_agreeing(setting: SettingName, new: str, old: str) -> None:
    assert setting.read({setting.name: new, setting.legacy: old}) == new


@pytest.mark.parametrize(
    ("setting", "new", "old"),
    [(RUNNER_TRACE_DEBUG, "1", ""), (RUNNER_TRACE_SEND_CAP_MS, "250", "300")],
)
def test_a_trace_setting_refuses_two_different_values(setting: SettingName, new: str, old: str) -> None:
    with pytest.raises(SettingConflict):
        setting.read({setting.name: new, setting.legacy: old})
