"""A hosted runner is seeded from the environment its host was handed, not the process's (component tier)."""

from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest

from blizzard.foundation.clock import SystemClock
from blizzard.runner.cli.host_command_root import host_command_root
from blizzard.runner.host_config import BuiltRunner, HostConfig
from blizzard.runner.host_seeding import HostedRunnerSeeder
from blizzard.runner.hosting.model import HaltedRunner
from tests.support.config_inputs import FLAG_REGISTRY, STRICT
from tests.support.host_files import write_minimal_host
from tests.support.runner_fakes import make_store


def _seeded(root: Path, environ: dict[str, str]) -> BuiltRunner | HaltedRunner:
    url = f"sqlite:///{root / 'runner.db'}"
    write_minimal_host(root, top=f'db_url = "{url}"\nhub_url = "http://127.0.0.1:9"')
    config = HostConfig.load(root, flag_registry=FLAG_REGISTRY, strict=STRICT, defer_tool_agreement=True)
    make_store(url)
    with host_command_root(
        config, clock=SystemClock(), environ=environ, collaborators={"seeder": HostedRunnerSeeder}
    ) as opened:
        (projection,) = cast(HostedRunnerSeeder, opened["seeder"]).seed(config.runners, lambda _line: None)
    return projection


def test_the_hosts_environ_supplies_the_runners_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BZ_HUB_TOKEN_RUNNER_LOCAL", "process-token")

    projection = _seeded(tmp_path, {"BZ_HUB_TOKEN_RUNNER_LOCAL": "host-token"})

    assert isinstance(projection, BuiltRunner)
    assert projection.config.hub_token == "host-token"


def test_the_hosts_environ_supplies_the_leftover_token_hint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BZ_HUB_TOKEN", raising=False)
    monkeypatch.delenv("BZ_HUB_TOKEN_RUNNER_LOCAL", raising=False)

    projection = _seeded(tmp_path, {"BZ_HUB_TOKEN": "leftover"})

    assert isinstance(projection, HaltedRunner)
    assert any("BZ_HUB_TOKEN is set in the environment" in error for error in projection.errors)
