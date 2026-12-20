"""A host whose key cannot be read, with no host serving its directory: a verb refuses the key only
where it needs one, behind its own refusals of the runner it names."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.support.config_inputs import load_host_config
from tests.support.runner_add_retire import (
    _registered,  # pyright: ignore[reportPrivateUsage]
    _run,  # pyright: ignore[reportPrivateUsage]
)
from tests.support.runner_fakes import runner_store_errors
from tests.support.runner_init_fakes import FakeInitHub, init_runner
from winter_fleet.cli.main import blizzard
from winter_fleet.foundation.clock import SystemClock
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.runner.host_keys import ENV_HOST_SECRET_KEY, host_key_provider
from winter_fleet.runner.host_layout import HostLayout
from winter_fleet.runner.store.wiring import build_host_stores

pytestmark = pytest.mark.usefixtures("short_host_sockets")

_REFUSED = f"Error: {ENV_HOST_SECRET_KEY} is not valid base64"


def _unreadable_key(tmp_path: Path, hub: FakeInitHub, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv(ENV_HOST_SECRET_KEY, raising=False)
    root = _registered(tmp_path, hub)
    monkeypatch.setenv(ENV_HOST_SECRET_KEY, "not base64!")
    return root


def _hosted_runner_ids(root: Path) -> frozenset[str]:
    engine = create_engine_from_url(load_host_config(root).db_url)
    try:
        stores = build_host_stores(engine, errors=runner_store_errors(), clock=SystemClock())
        return stores.hosted_runners.hosted_runner_ids()
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "verb",
    [("tick",), ("retire",), ("token", "set")],
    ids=["tick", "retire", "token-set"],
)
def test_a_runner_the_host_lacks_is_refused_ahead_of_the_key(
    tmp_path: Path, fake_init_hub: FakeInitHub, monkeypatch: pytest.MonkeyPatch, verb: tuple[str, ...]
) -> None:
    root = _unreadable_key(tmp_path, fake_init_hub, monkeypatch)

    result = init_runner(fake_init_hub).invoke(
        blizzard, ["runner", *verb, "--runner", "ghost", "--dir", str(root)], input="tok\n"
    )

    assert result.exit_code == 1, result.output
    assert "declares no runner 'ghost'" in result.output
    assert ENV_HOST_SECRET_KEY not in result.output


@pytest.mark.parametrize("verb", [("tick",), ("token", "set")], ids=["tick", "token-set"])
def test_a_verb_needing_the_key_refuses_it_in_one_line(
    tmp_path: Path, fake_init_hub: FakeInitHub, monkeypatch: pytest.MonkeyPatch, verb: tuple[str, ...]
) -> None:
    root = _unreadable_key(tmp_path, fake_init_hub, monkeypatch)

    result = init_runner(fake_init_hub).invoke(
        blizzard, ["runner", *verb, "--runner", "runner-local", "--dir", str(root)], input="tok\n"
    )

    assert result.exit_code == 1, result.output
    assert _REFUSED in result.output


def test_a_stopped_retire_needs_no_key(
    tmp_path: Path, fake_init_hub: FakeInitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _unreadable_key(tmp_path, fake_init_hub, monkeypatch)

    result = _run(fake_init_hub, "retire", "--runner", "runner-local", "--dir", str(root))

    assert result.exit_code == 0, result.output
    assert "recorded it retired in the stopped host's store" in result.output


def test_add_refuses_the_workspace_it_is_given_ahead_of_the_key(
    tmp_path: Path, fake_init_hub: FakeInitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _unreadable_key(tmp_path, fake_init_hub, monkeypatch)

    result = _run(fake_init_hub, "add", "r2", "--project", "default", "--workspace", "nope", "--dir", str(root))

    assert result.exit_code == 1, result.output
    assert "nope" in result.output
    assert ENV_HOST_SECRET_KEY not in result.output


def test_add_refuses_the_key_in_one_line_with_nothing_minted_or_hosted(
    tmp_path: Path, fake_init_hub: FakeInitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _unreadable_key(tmp_path, fake_init_hub, monkeypatch)

    result = _run(fake_init_hub, "add", "r2", "--project", "default", "--dir", str(root))

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
    assert f"Error: runner r2 was not added: {ENV_HOST_SECRET_KEY} is not valid base64\n" in result.output
    assert fake_init_hub.admin.held == {"hs_init1": ["rn_init1"]}
    assert _hosted_runner_ids(root) == {"rn_init1"}


def _lose_the_current_key(keys_dir: Path) -> None:
    for key in keys_dir.glob("*.key"):
        key.unlink()


def _garble_the_index(keys_dir: Path) -> None:
    (keys_dir / "meta.json").write_text("not json")


def _block_the_directory(keys_dir: Path) -> None:
    shutil.rmtree(keys_dir)
    keys_dir.write_text("")


@pytest.mark.parametrize(
    ("damage", "reason"),
    [
        (_lose_the_current_key, "is missing from"),
        (_garble_the_index, "does not name a current secret key generation"),
        (_block_the_directory, "File exists"),
    ],
    ids=["current-key-gone", "index-garbled", "directory-unusable"],
)
def test_add_refuses_a_damaged_directory_key_with_nothing_minted_or_hosted(
    tmp_path: Path,
    fake_init_hub: FakeInitHub,
    monkeypatch: pytest.MonkeyPatch,
    damage: Callable[[Path], None],
    reason: str,
) -> None:
    monkeypatch.delenv(ENV_HOST_SECRET_KEY, raising=False)
    root = _registered(tmp_path, fake_init_hub)
    keys_dir = HostLayout(root).secret_keys_dir
    host_key_provider({}, HostLayout(root), mint=True)
    damage(keys_dir)

    result = _run(fake_init_hub, "add", "r2", "--project", "default", "--dir", str(root))

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "Error: runner r2 was not added: " in result.output
    assert reason in result.output
    assert fake_init_hub.admin.held == {"hs_init1": ["rn_init1"]}
    assert _hosted_runner_ids(root) == {"rn_init1"}
