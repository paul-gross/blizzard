"""The command lines the winter CLI adapter launches (component tier): real children, against stand-in ``uv`` and
``winter`` executables on a ``PATH`` that holds nothing else."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.support.child_launch import winter_cli, workspace_launch
from tests.support.winter_provider_fakes import FakeGit
from winter_fleet.runner.config import HostWorkspace
from winter_fleet.runner.environments.factory import build_workspace_provider
from winter_fleet.runner.environments.internal.winter_provider import WinterWorkspaceProvider


@pytest.fixture
def launches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Make stand-in ``uv`` and ``winter`` the whole ``PATH``; each launch appends ``<cwd>|<argv>`` to the log."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "launches.log"
    for name in ("uv", "winter"):
        tool = bin_dir / name
        tool.write_text(
            f'#!/bin/sh\necho "$PWD|{name} $*" >> "{log}"\n'
            """case "$*" in
*capabilities*|*'inspect worktrees'*) echo "[]" ;;
*'env show'*) echo '{"runtime": {"unavailable": "no service provider is configured"}}' ;;
*'env create'*) /bin/mkdir -p e1 ;;
esac
"""
        )
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))
    return log


def test_a_vendored_cli_acquire_launches_only_uv_run(launches: Path, tmp_path: Path) -> None:
    """With no ``mise`` on ``PATH`` and no ``mise.toml`` in the vendored CLI, an acquire completes."""
    workspace = tmp_path / "workspace"
    cli = workspace / "tools" / "winter-cli"
    cli.mkdir(parents=True)
    provider = WinterWorkspaceProvider(
        str(workspace),
        env_pool=["e1"],
        winter=winter_cli(),
        git=FakeGit(),
    )

    provider.acquire("ch_1", 1, held_ids=[])

    run = f"{cli}|uv run --project {cli} winter"
    assert launches.read_text().splitlines() == [
        f"{run} ws pull --standalone",
        f"{run} ws init e1",
        f"{run} capabilities --json",
        f"{run} provision e1",
    ]


def test_without_a_vendored_cli_winter_runs_from_path(launches: Path, tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    winter_cli().run(workspace, ["ws", "init", "e1"])

    assert launches.read_text().splitlines() == [f"{workspace}|winter ws init e1"]


def test_a_winter_workspace_acquire_launches_the_rust_cli_past_a_vendored_one(launches: Path, tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    (workspace / "tools" / "winter-cli").mkdir(parents=True)
    provider = build_workspace_provider(
        HostWorkspace("ws", provider="winter-workspace", root=str(workspace), envs=("e1",)).settings(tmp_path),
        launch=workspace_launch(),
    )

    provider.acquire("ch_1", 1, held_ids=[])

    run = f"{workspace}|winter workspace"
    assert launches.read_text().splitlines() == [
        f"{run} pull --standalone",
        f"{run} env create e1",
        f"{run} env show workspace --json",
        f"{run} provision e1",
        f"{run} inspect worktrees --json",
    ]
