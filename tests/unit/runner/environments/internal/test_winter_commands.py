"""The Rust CLI's commands through a whole reset, and what its service probe reports."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from tests.support.winter_provider_fakes import FakeGit
from winter_fleet.runner.environments.internal.winter_commands import WINTER_WORKSPACE
from winter_fleet.runner.environments.internal.winter_provider import WinterWorkspaceProvider
from winter_fleet.runner.environments.provider import WorktreeTarget


class _RustWinter:
    """Records each run, and answers the worktree listing with one ``api`` worktree and the probe with ``runtime``."""

    def __init__(self, root: Path, runtime: dict[str, object]) -> None:
        self.runs: list[str] = []
        self._answers: dict[str, object] = {
            "workspace inspect worktrees --json": [
                {"kind": "worktree", "env": "e1", "repo": "api", "path": str(root / "e1" / "api")}
            ],
            "workspace env show workspace --json": {"runtime": runtime},
        }

    def run(self, workspace_root: Path, args: Sequence[str]) -> None:
        self.runs.append(" ".join(args))

    def capture(self, workspace_root: Path, args: Sequence[str]) -> str:
        return json.dumps(self._answers[" ".join(args)])


def _acquire(root: Path, runtime: dict[str, object]) -> list[str]:
    (root / "e1").mkdir()
    winter = _RustWinter(root, runtime)
    git = FakeGit({str(root / "e1" / "api"): "git@forge.example:acme/api.git"})
    provider = WinterWorkspaceProvider(
        str(root), env_pool=["e1"], base_branch="master", winter=winter, commands=WINTER_WORKSPACE, git=git
    )
    target = WorktreeTarget("repo_api", "api", "acme", "api", "next", inherited=False)
    provider.acquire("ch_1", 1, held_ids=[], targets=[target])
    return winter.runs


def test_a_reused_environment_is_reset_through_the_rust_commands(tmp_path: Path) -> None:
    assert _acquire(tmp_path, {"providers": [{"provider": "docker"}], "unavailable": None}) == [
        "workspace pull --standalone",
        "workspace fetch e1",
        "workspace checkout e1 master --force",
        "workspace disconnect e1",
        "workspace env create e1",
        "workspace reset e1/api origin/next --hard --force",
        "workspace service down e1",
        "workspace provision e1",
    ]


@pytest.mark.parametrize(
    ("reason", "stops"),
    [
        ("no service provider is configured", False),
        # Winter names the fault when the teardown runs, so the acquire fails rather than skip it.
        ("a provider uses the removed configuration layout", True),
        ("could not identify configured providers", True),
    ],
)
def test_services_are_stopped_unless_the_workspace_configures_no_provider(
    tmp_path: Path, reason: str, stops: bool
) -> None:
    runs = _acquire(tmp_path, {"providers": [], "unavailable": reason})

    assert ("workspace service down e1" in runs) is stops
