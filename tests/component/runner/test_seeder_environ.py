"""A hosted runner is seeded over its sealed token alone: neither the environment its host was handed nor the
directory's ``.env`` gives it one (component tier)."""

from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest

from tests.support.config_inputs import FLAG_REGISTRY, STRICT
from tests.support.host_files import TEST_RUNNER_ID, write_minimal_host
from tests.support.hub_tokens import opened_hub_token, seal_runner_token
from tests.support.runner_fakes import make_store
from winter_fleet.foundation.clock import SystemClock
from winter_fleet.runner.cli.host_command_root import host_command_root
from winter_fleet.runner.host_config import BuiltRunner, HostConfig
from winter_fleet.runner.host_seeding import HostedRunnerSeeder
from winter_fleet.runner.hosting.model import HaltedRunner

_VARIABLE = "BZ_HUB_TOKEN_RUNNER_LOCAL"


def _seeded(root: Path, environ: dict[str, str]) -> BuiltRunner | HaltedRunner:
    with host_command_root(
        _config(root), clock=SystemClock(), environ=environ, collaborators={"seeder": HostedRunnerSeeder}
    ) as opened:
        (projection,) = cast(HostedRunnerSeeder, opened["seeder"]).seed(_config(root).runners, lambda _line: None)
    return projection


def _config(root: Path) -> HostConfig:
    return HostConfig.load(root, flag_registry=FLAG_REGISTRY, strict=STRICT, defer_tool_agreement=True)


def _host(root: Path) -> str:
    url = f"sqlite:///{root / 'runner.db'}"
    write_minimal_host(root, top=f'db_url = "{url}"\nhub_url = "http://127.0.0.1:9"')
    make_store(url)
    return url


def test_a_runner_holding_no_sealed_token_halts_naming_token_set_while_its_variable_is_set_everywhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = _host(tmp_path)
    (tmp_path / ".env").write_text(f"{_VARIABLE}=dotenv-token\n")
    monkeypatch.setenv(_VARIABLE, "process-token")

    projection = _seeded(tmp_path, {_VARIABLE: "host-token"})

    assert isinstance(projection, HaltedRunner)
    assert any("has no hub token: set it with `winter-fleet runner token set --runner" in e for e in projection.errors)
    assert not any(_VARIABLE in error for error in projection.errors)
    assert not opened_hub_token(tmp_path, url, TEST_RUNNER_ID, environ={}).value


def test_a_runner_presents_its_sealed_token_over_its_variable(tmp_path: Path) -> None:
    url = _host(tmp_path)
    seal_runner_token(tmp_path, url, TEST_RUNNER_ID, "sealed-token", environ={})

    projection = _seeded(tmp_path, {_VARIABLE: "host-token"})

    assert isinstance(projection, BuiltRunner)
    assert projection.config.hub_token == "sealed-token"
