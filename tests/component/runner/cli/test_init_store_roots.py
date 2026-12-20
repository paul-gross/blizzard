"""``runner init`` reads and writes the store through roots that each close before the store can move: a re-add that
sets the store aside mid-join, after a root has read it, records the joined runner's identity row in the fresh store."""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing
from datetime import datetime
from pathlib import Path

import pytest
from click.testing import Result
from sqlalchemy import Engine

from tests.support.config_inputs import load_host_config
from tests.support.hub_tokens import drop_sealed_tokens
from tests.support.runner_init_fakes import FakeInitHub, init_runner
from winter_fleet.cli.main import blizzard
from winter_fleet.foundation.platform_tracing.handle import IPlatformTracing
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.host_layout import HostLayout
from winter_fleet.runner.runtime import Runtime, SetAsideStore, sqlite_store_file
from winter_fleet.runner.store import wiring as store_wiring

_HUB = "http://hub.test:8421"


def _init(hub: FakeInitHub, root: Path, *args: str) -> Result:
    return init_runner(hub).invoke(blizzard, ["runner", "init", str(root), "--hub", _HUB, *args])


def _identity_rows(store: Path) -> list[tuple[str, str]]:
    with closing(sqlite3.connect(store)) as conn:
        return [(row[0], row[1]) for row in conn.execute("SELECT runner_id, runner_name FROM runner_identity")]


def _lose_the_key(key: Path) -> None:
    key.unlink()


def _make_the_key_unreadable(key: Path) -> None:
    key.chmod(0)


@pytest.mark.parametrize(
    ("damage", "reason"),
    [(_lose_the_key, "is missing from"), (_make_the_key_unreadable, "Permission denied")],
    ids=["current-key-gone", "current-key-unreadable"],
)
def test_a_key_that_cannot_seal_refuses_a_readd_before_the_hub_add_and_the_set_aside(
    tmp_path: Path, fake_init_hub: FakeInitHub, damage: Callable[[Path], None], reason: str
) -> None:
    if damage is _make_the_key_unreadable and os.geteuid() == 0:
        pytest.skip("root reads a file whatever its mode")
    root = tmp_path / "host"
    assert _init(fake_init_hub, root).exit_code == 0
    db_url = load_host_config(root).db_url
    store = sqlite_store_file(db_url)
    HostLayout(root).config_path.unlink()
    drop_sealed_tokens(db_url)
    (key,) = HostLayout(root).secret_keys_dir.glob("*.key")
    damage(key)

    refused = _init(fake_init_hub, root, "--allow-readd")

    assert refused.exit_code == 1, refused.output
    assert isinstance(refused.exception, SystemExit), refused.exception
    assert "Error: " in refused.output
    assert reason in refused.output
    assert [added.runner_id for added in fake_init_hub.admin.added] == ["rn_init1"]
    assert len(fake_init_hub.admin.hosts) == 1
    assert [p for p in store.parent.iterdir() if p.name.startswith("host.db.")] == []


def test_a_readd_setting_the_store_aside_after_a_root_read_it_records_the_identity_row_in_the_fresh_store(
    tmp_path: Path, fake_init_hub: FakeInitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "host"
    assert _init(fake_init_hub, root).exit_code == 0
    db_url = load_host_config(root).db_url
    store = sqlite_store_file(db_url)
    HostLayout(root).config_path.unlink()
    drop_sealed_tokens(db_url)
    events: list[str] = []
    original_open = store_wiring.open_engine
    original_reset = Runtime.reset_store

    def open_engine(config: RunnerConfig, tracing: IPlatformTracing) -> Iterator[Engine]:
        opened = original_open(config, tracing)
        engine = next(opened)
        events.append("engine built")
        try:
            yield engine
        finally:
            next(opened, None)
            events.append("engine disposed")

    def reset_store(self: Runtime, *, now: datetime) -> SetAsideStore:
        events.append("set aside")
        return original_reset(self, now=now)

    monkeypatch.setattr(store_wiring, "open_engine", open_engine)
    monkeypatch.setattr(Runtime, "reset_store", reset_store)

    readded = _init(fake_init_hub, root, "--allow-readd")

    assert readded.exit_code == 0, readded.output
    moved = events.index("set aside")
    before, after = events[:moved], events[moved + 1 :]
    assert "engine built" in before, "a root read the store before it was set aside"
    assert before.count("engine built") == before.count("engine disposed")
    assert after.count("engine built") == after.count("engine disposed") >= 1
    (aside,) = [p for p in store.parent.iterdir() if p.name.startswith("host.db.")]
    assert _identity_rows(store) == [("rn_init2", "runner-local")]
    assert _identity_rows(aside) == [("rn_init1", "runner-local")]
