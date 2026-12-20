"""The ingest edge resolves home and symlinks before the pure path decision."""

import os
import tomllib
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import pytest

from tests.support.config_inputs import load_host_config
from tests.support.runner_ingest import MOVING, MOVING_ID, two_hosts
from tests.support.runner_init_fakes import FakeInitHub
from winter_fleet.foundation.clock import SystemClock
from winter_fleet.runner.cli.store_file_roots import ingest_root
from winter_fleet.runner.host_config import HostConfig
from winter_fleet.runner.host_layout import HostLayout
from winter_fleet.runner.runner_ingest import IngestOptions
from winter_fleet.runner.runtime import runner_store_migrations
from winter_fleet.runner.transfer.ingest import RunnerIngest


@contextmanager
def _ingest(here: HostConfig) -> Generator[RunnerIngest]:
    """The ingest into ``here`` from a white-box root over the verb's areas, its hub never reached."""
    options = IngestOptions(holder=lambda _path: None, migrations=runner_store_migrations, environ=os.environ)
    with ingest_root(
        here,
        FakeInitHub(),  # pyright: ignore[reportArgumentType]
        options,
        clock=SystemClock(),
        owner="test ingest",
    ) as ingest:
        yield ingest


def _plan(here: HostConfig, there: Path) -> tuple[str, tuple[tuple[Path, Path], ...]]:
    with _ingest(here) as ingest:
        source = ingest.sources.open_host(there)
        entry = ingest.sources.runner(source, MOVING)
        return ingest._runner_plan(source, entry, {})  # pyright: ignore[reportPrivateUsage]


def test_path_preparation_expands_home_and_resolves_symlink_containment(
    tmp_path: Path, fake_init_hub: FakeInitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    hosts = two_hosts(tmp_path, fake_init_hub)
    here = load_host_config(hosts.here)
    home = hosts.there / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    (home / "marker").write_text("marker")
    outside = tmp_path / "outside"
    outside.mkdir()
    (hosts.there / "escape").symlink_to(outside, target_is_directory=True)
    text = HostLayout(hosts.there).config_path.read_text()
    before, after = text.split(f'name = "{MOVING}"', 1)
    after = after.replace('runner_prompt_file = ""', 'runner_prompt_file = "~/marker"', 1)
    after = after.replace('transcripts_root = ""', 'transcripts_root = "escape/missing"', 1)
    HostLayout(hosts.there).config_path.write_text(before + f'name = "{MOVING}"' + after)
    table, files = _plan(here, hosts.there)
    parsed = tomllib.loads(table)["runner"][0]
    assert parsed["runner_prompt_file"] == str(hosts.here / "ingested" / MOVING_ID / "home" / "marker")
    assert parsed["transcripts_root"] == "escape/missing"
    assert (home / "marker", hosts.here / "ingested" / MOVING_ID / "home" / "marker") in files
    assert all(not str(located).startswith(str(outside)) for located, _ in files)


@pytest.mark.parametrize("literal", ['""', "42"])
def test_empty_or_non_string_path_values_are_not_rewritten(
    tmp_path: Path, fake_init_hub: FakeInitHub, literal: str
) -> None:
    hosts = two_hosts(tmp_path, fake_init_hub)
    here = load_host_config(hosts.here)
    text = HostLayout(hosts.there).config_path.read_text()
    before, after = text.split(f'name = "{MOVING}"', 1)
    after = after.replace('runner_prompt_file = ""', f"runner_prompt_file = {literal}", 1)
    HostLayout(hosts.there).config_path.write_text(before + f'name = "{MOVING}"' + after)
    table, files = _plan(here, hosts.there)
    assert tomllib.loads(table)["runner"][0]["runner_prompt_file"] == tomllib.loads(f"value = {literal}")["value"]
    assert all(located not in (hosts.there, hosts.there / "42") for located, _ in files)
