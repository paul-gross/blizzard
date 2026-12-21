"""The ``.env`` rules a runner token's moves stand on: a removed assignment takes every repeat of it and nothing else,
and the driver's removal leaves a file holding no assignment as it was."""

from __future__ import annotations

from pathlib import Path

import pytest

from winter_fleet.foundation.setting_names import SettingConflict
from winter_fleet.runner.hub.internal.token_file import HubTokenFile
from winter_fleet.runner.hub.token_file import assigned_token, with_token, without_token


def test_a_removed_token_takes_every_assignment_of_it_and_keeps_every_other_line() -> None:
    text = "# kept\nBZ_HUB_TOKEN_R2=one\nBZ_HOST_TOKEN=host\n BZ_HUB_TOKEN_R2 = 'two'\nBZ_HUB_TOKEN_R3=three\n"

    removed = without_token(text, "BZ_HUB_TOKEN_R2")

    assert removed == "# kept\nBZ_HOST_TOKEN=host\nBZ_HUB_TOKEN_R3=three\n"
    assert assigned_token(removed, "BZ_HUB_TOKEN_R2") == ""
    assert without_token("BZ_HUB_TOKEN_R2=one\n", "BZ_HUB_TOKEN_R2") == ""


def test_a_written_token_replaces_the_first_assignment_in_place_and_collapses_repeats() -> None:
    text = "# kept\nBZ_HUB_TOKEN_R2=one\nBZ_HOST_TOKEN=host\nBZ_HUB_TOKEN_R2='two'\n"

    assert with_token(text, "BZ_HUB_TOKEN_R2", "new") == "# kept\nBZ_HUB_TOKEN_R2=new\nBZ_HOST_TOKEN=host\n"
    assert with_token("BZ_HOST_TOKEN=host", "BZ_HUB_TOKEN_R2", "new") == "BZ_HOST_TOKEN=host\nBZ_HUB_TOKEN_R2=new\n"
    assert with_token("", "BZ_HUB_TOKEN_R2", "new") == "BZ_HUB_TOKEN_R2=new\n"


def test_the_drivers_removal_rewrites_only_a_file_holding_the_assignment(tmp_path: Path) -> None:
    token = HubTokenFile.of(tmp_path, "BZ_HUB_TOKEN_R2")
    token.remove()
    assert not token.path.exists()
    token.path.write_text("BZ_HOST_TOKEN=host\n")
    before = token.path.stat().st_mtime_ns
    token.remove()
    assert token.path.stat().st_mtime_ns == before
    token.write("one")
    token.remove()
    assert token.path.read_text() == "BZ_HOST_TOKEN=host\n"


def test_a_winter_token_variable_reads_its_deprecated_assignment_while_it_has_none() -> None:
    assert assigned_token("BZ_HOST_TOKEN=host\n", "WR_HOST_TOKEN") == "host"
    assert assigned_token("WR_HOST_TOKEN=host\nBZ_HOST_TOKEN=host\n", "WR_HOST_TOKEN") == "host"
    assert assigned_token("BZ_HUB_TOKEN_R2=one\n", "WR_HUB_TOKEN_R2") == "one"


def test_two_assignments_that_disagree_refuse_naming_the_names_and_never_a_value() -> None:
    with pytest.raises(SettingConflict) as raised:
        assigned_token("WR_HOST_TOKEN=one\nBZ_HOST_TOKEN=two\n", "WR_HOST_TOKEN")
    assert "WR_HOST_TOKEN" in str(raised.value) and "=" not in str(raised.value)


def test_a_write_keeps_the_name_the_file_already_assigns() -> None:
    assert with_token("BZ_HOST_TOKEN=old\n", "WR_HOST_TOKEN", "new") == "BZ_HOST_TOKEN=new\n"
    assert with_token("", "WR_HOST_TOKEN", "new") == "WR_HOST_TOKEN=new\n"
    assert without_token("BZ_HOST_TOKEN=old\nkept=1\n", "WR_HOST_TOKEN") == "kept=1\n"


@pytest.mark.parametrize(
    ("token_env", "legacy"), [("WR_HOST_TOKEN", "BZ_HOST_TOKEN"), ("WR_HUB_TOKEN_R2", "BZ_HUB_TOKEN_R2")]
)
def test_a_write_over_both_names_collapses_them_to_the_winter_one(token_env: str, legacy: str) -> None:
    text = f"# kept\n{legacy}=old\n{token_env}=old\nOTHER=x\n"

    written = with_token(text, token_env, "new")

    assert written == f"# kept\n{token_env}=new\nOTHER=x\n"
    assert assigned_token(written, token_env) == "new"
