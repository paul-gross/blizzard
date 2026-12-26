"""``winter_fleet.foundation.operator_sessions.internal.session_file`` — the CLI's local
session-token file (unit tier).

Pins the two acceptance-criteria facts directly: the file (and its parent directory)
are created owner-only, and ``logout`` removes the entry. The real machine's state and
config dirs are never touched — ``conftest``'s suite-wide fixture redirects them already."""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

import pytest

from winter_fleet.foundation.operator_sessions import SessionStoreClosed
from winter_fleet.foundation.operator_sessions.internal import session_file
from winter_fleet.foundation.operator_sessions.internal.session_file import SessionFile


def test_load_session_is_none_when_nothing_stored() -> None:
    assert SessionFile.of().load("http://127.0.0.1:8421") is None


def test_save_then_load_round_trips() -> None:
    SessionFile.of().save("http://127.0.0.1:8421", "the-token")
    assert SessionFile.of().load("http://127.0.0.1:8421") == "the-token"


def test_save_session_writes_owner_only_permissions() -> None:
    SessionFile.of().save("http://127.0.0.1:8421", "the-token")
    path = SessionFile.of().path
    file_mode = stat.S_IMODE(path.stat().st_mode)
    dir_mode = stat.S_IMODE(path.parent.stat().st_mode)
    assert file_mode == stat.S_IRUSR | stat.S_IWUSR
    assert dir_mode == stat.S_IRWXU


def test_save_session_keys_by_hub_url_independently() -> None:
    SessionFile.of().save("http://127.0.0.1:8421", "token-a")
    SessionFile.of().save("http://127.0.0.1:9000", "token-b")
    assert SessionFile.of().load("http://127.0.0.1:8421") == "token-a"
    assert SessionFile.of().load("http://127.0.0.1:9000") == "token-b"


def test_delete_session_removes_only_the_named_entry() -> None:
    SessionFile.of().save("http://127.0.0.1:8421", "token-a")
    SessionFile.of().save("http://127.0.0.1:9000", "token-b")

    SessionFile.of().delete("http://127.0.0.1:8421")

    assert SessionFile.of().load("http://127.0.0.1:8421") is None
    assert SessionFile.of().load("http://127.0.0.1:9000") == "token-b"


def test_delete_session_is_a_no_op_when_nothing_is_stored() -> None:
    SessionFile.of().delete("http://127.0.0.1:8421")  # must not raise
    assert SessionFile.of().load("http://127.0.0.1:8421") is None


def test_delete_session_removes_the_file_once_the_last_entry_is_gone() -> None:
    SessionFile.of().save("http://127.0.0.1:8421", "token-a")
    SessionFile.of().delete("http://127.0.0.1:8421")
    assert not SessionFile.of().path.is_file()


@pytest.mark.parametrize(
    ("saved_as", "looked_up_as"),
    [("http://127.0.0.1:8421/", "http://127.0.0.1:8421"), ("http://127.0.0.1:8421", "http://127.0.0.1:8421/")],
)
def test_a_trailing_slash_names_the_same_hub(saved_as: str, looked_up_as: str) -> None:
    SessionFile.of().save(saved_as, "the-token")
    assert SessionFile.of().load(looked_up_as) == "the-token"

    SessionFile.of().delete(looked_up_as)

    assert SessionFile.of().load(saved_as) is None


def test_saving_under_a_trailing_slash_stores_the_stripped_url() -> None:
    SessionFile.of().save("http://127.0.0.1:8421/", "the-token")
    assert json.loads(SessionFile.of().path.read_text()) == {"http://127.0.0.1:8421": "the-token"}


def test_an_entry_written_with_a_trailing_slash_still_resolves() -> None:
    path = SessionFile.of().path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"http://127.0.0.1:8421/": "the-token"}))
    assert SessionFile.of().load("http://127.0.0.1:8421") == "the-token"


def _write_legacy(sessions: dict[str, str], which: int = -1) -> SessionFile:
    store = SessionFile.of()
    old = store.legacy[which]
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_text(json.dumps(sessions))
    return store


linux_only = pytest.mark.skipif(sys.platform in ("darwin", "win32"), reason="XDG state home is Linux behavior")


@linux_only
def test_the_file_lives_under_the_state_home_and_nothing_is_created_under_the_config_home(tmp_path: Path) -> None:
    store = SessionFile.of()
    store.save("http://127.0.0.1:8421", "the-token")

    assert store.path == tmp_path / "state" / "winter" / "fleet" / "sessions.json"
    assert store.legacy == (
        tmp_path / "config" / "blizzard" / "winter" / "fleet" / "sessions.json",
        tmp_path / "config" / "blizzard" / "blizzard" / "sessions.json",
    )
    assert not (tmp_path / "config").exists()


@linux_only
@pytest.mark.parametrize("value", [None, "", "relative/state"])
def test_an_unset_or_relative_state_home_falls_back(
    value: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if value is None:
        monkeypatch.delenv("XDG_STATE_HOME")
    else:
        monkeypatch.setenv("XDG_STATE_HOME", value)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))

    assert SessionFile.of().path == tmp_path / "home" / ".local" / "state" / "winter" / "fleet" / "sessions.json"


@pytest.mark.parametrize("state", [None, "/elsewhere/state", "relative/state"])
@pytest.mark.parametrize("config", [None, "xdg-config"])
def test_on_macos_the_file_stays_in_application_support_whatever_xdg_says(
    state: str | None, config: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from platformdirs.macos import MacOS

    monkeypatch.setattr(session_file.sys, "platform", "darwin")
    monkeypatch.setattr(session_file.platformdirs, "user_config_dir", lambda: MacOS().user_config_dir)
    for name, value in (("XDG_STATE_HOME", state), ("XDG_CONFIG_HOME", config and str(tmp_path / config))):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    support = tmp_path / "home" / "Library" / "Application Support"

    store = SessionFile.of()

    assert store.path == support / "winter" / "fleet" / "sessions.json"
    old_home = support if config is None else tmp_path / config
    expected = (old_home / "winter" / "fleet" / "sessions.json", old_home / "blizzard" / "sessions.json")
    assert store.legacy == tuple(old for old in expected if old != store.path)


@pytest.mark.parametrize("which", [0, 1])
def test_an_old_file_is_read_while_the_state_one_is_absent_and_never_written(which: int) -> None:
    store = _write_legacy({"http://127.0.0.1:8421": "old-token"}, which)

    assert store.load("http://127.0.0.1:8421") == "old-token"
    assert not store.path.exists()


def test_the_newer_old_file_wins_over_the_blizzard_one() -> None:
    _write_legacy({"http://127.0.0.1:8421": "blizzard"}, 1)
    store = _write_legacy({"http://127.0.0.1:8421": "config"}, 0)

    assert store.load("http://127.0.0.1:8421") == "config"


@pytest.mark.parametrize("which", [0, 1])
def test_the_first_sign_in_carries_every_old_session_over(which: int) -> None:
    old = {"http://127.0.0.1:8421": "old-a", "http://127.0.0.1:9000": "old-b"}
    store = _write_legacy(old, which)

    store.save("http://127.0.0.1:8421", "new-a")

    assert json.loads(store.path.read_text()) == {"http://127.0.0.1:8421": "new-a", "http://127.0.0.1:9000": "old-b"}
    assert json.loads(store.legacy[which].read_text()) == old
    assert stat.S_IMODE(store.path.stat().st_mode) == stat.S_IRUSR | stat.S_IWUSR
    assert stat.S_IMODE(store.path.parent.stat().st_mode) == stat.S_IRWXU


@pytest.mark.parametrize("which", [0, 1])
def test_logging_out_of_an_old_session_writes_the_state_file(which: int) -> None:
    store = _write_legacy({"http://127.0.0.1:8421": "old-token", "http://127.0.0.1:9000": "old-b"}, which)

    store.delete("http://127.0.0.1:8421")

    assert json.loads(store.path.read_text()) == {"http://127.0.0.1:9000": "old-b"}
    assert store.load("http://127.0.0.1:8421") is None


@pytest.mark.parametrize("which", [0, 1])
def test_logout_after_save_does_not_resurrect_an_old_token(which: int) -> None:
    store = _write_legacy({"http://127.0.0.1:8421": "old-token"}, which)
    store.save("http://127.0.0.1:8421", "new-token")

    store.delete("http://127.0.0.1:8421")

    assert store.path.is_file()
    assert store.load("http://127.0.0.1:8421") is None


def test_a_fleet_session_holds_no_sign_in_and_opens_no_file(monkeypatch: pytest.MonkeyPatch) -> None:
    _write_legacy({"http://127.0.0.1:8421": "old-token"})
    SessionFile.of().save("http://127.0.0.1:8421", "the-token")
    path = SessionFile.of().path
    before = path.read_bytes()
    monkeypatch.setenv("WR_FLEET", "1")
    store = SessionFile.of()

    with monkeypatch.context() as patched:
        for opener in ("open", "read_text", "write_text", "unlink"):
            patched.delattr(Path, opener)
        assert store.load("http://127.0.0.1:8421") is None
        store.delete("http://127.0.0.1:8421")
        with pytest.raises(SessionStoreClosed, match="a fleet session cannot sign in or out of a hub"):
            store.save("http://127.0.0.1:8421", "another")

    assert path.read_bytes() == before
