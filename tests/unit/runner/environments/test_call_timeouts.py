"""A workspace's ``git`` and ``winter`` calls are bounded by its timeout settings, an unset key keeping each
provider's own bound."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import pytest

from tests.support.child_launch import tool_env
from winter_fleet.runner.config import HostWorkspace
from winter_fleet.runner.environments.checks import CheckOperations
from winter_fleet.runner.environments.factory import WorkspaceLaunch, build_workspace_provider
from winter_fleet.runner.environments.provider import IWorkspaceProvider, WorkspaceRepo
from winter_fleet.runner.process.child_processes import ChildRun, IChildProcesses


@dataclass
class _Children:
    """Records every launch's program and timeout; the ``hung`` program's launches time out."""

    hung: str = ""
    launches: list[tuple[str, float]] = field(default_factory=list[tuple[str, float]])

    def run(self, command: Sequence[str], *, timeout: float, **_: Any) -> ChildRun:
        self.launches.append((command[0], timeout))
        if command[0] == self.hung:
            return ChildRun(exit_code=None, stdout="", stderr="", timed_out=True)
        return ChildRun(exit_code=0, stdout="[]", stderr="", timed_out=False)

    def timeouts(self, program: str) -> set[float]:
        return {timeout for launched, timeout in self.launches if launched == program}


def _provider(tmp_path: Path, children: _Children, kind: str, **settings: float) -> IWorkspaceProvider:
    workspace = HostWorkspace(
        "ws",
        provider=kind,
        root=str(tmp_path / "ws"),
        repos=(WorkspaceRepo("toy", "file:///toy.git"),),
        **cast(Any, settings),
    )
    launch = WorkspaceLaunch(children=cast(IChildProcesses, children), env=tool_env())
    # A worktree for the winter reset to clean.
    (tmp_path / "ws" / "e1" / "toy" / ".git").mkdir(parents=True, exist_ok=True)
    return build_workspace_provider(workspace.settings(tmp_path), launch=launch)


@pytest.mark.parametrize(
    ("kind", "program", "settings", "bound"),
    [
        ("basic", "git", {"git_timeout_seconds": 7.0}, 7.0),
        ("winter", "git", {"git_timeout_seconds": 7.0}, 7.0),
        ("winter", "winter", {"winter_timeout_seconds": 9.0}, 9.0),
        ("basic", "git", {}, 300),
        ("winter", "git", {}, 60),
        ("winter", "winter", {}, 120),
        ("winter-workspace", "git", {}, 60),
        ("winter-workspace", "winter", {"winter_timeout_seconds": 9.0}, 9.0),
    ],
)
def test_a_call_outliving_its_timeout_fails_the_acquire(
    tmp_path: Path, kind: str, program: str, settings: dict[str, float], bound: float
) -> None:
    children = _Children(hung=program)
    provider = _provider(tmp_path, children, kind, **settings)

    with pytest.raises(RuntimeError, match=f"timed out.* after {bound}"):
        provider.acquire("ch_1", 1, [])

    assert children.timeouts(program) == {bound}


@pytest.mark.parametrize("kind", ["basic", "winter"])
@pytest.mark.parametrize(("settings", "bound"), [({"git_timeout_seconds": 7.0}, 7.0), ({}, 60)])
def test_check_inspection_git_takes_the_git_timeout(
    tmp_path: Path, kind: str, settings: dict[str, float], bound: float
) -> None:
    children = _Children()

    provider = cast(CheckOperations, _provider(tmp_path, children, kind, **settings))

    provider.inspection.git(tmp_path, "status")

    assert children.timeouts("git") == {bound}
