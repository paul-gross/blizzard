"""Drive the real winter CLI against a workspace root (package-private).

Two invocation shapes: the workspace's **own** ``tools/winter-cli`` via ``uv run`` with cwd pinned to it, so winter's
cwd-walk-up root resolution lands on this workspace, when the binding takes a vendored CLI and there is one; else the
``winter`` on ``PATH``, from the workspace root. Each launch goes through the injected seam under the tool
profile (``bzh:dependency-inversion``); a failure is wrapped once and logged."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from winter_fleet.foundation.logging import get_logger
from winter_fleet.runner.process.child_env import IToolProfile
from winter_fleet.runner.process.child_processes import IChildProcesses

_log = get_logger("winter_fleet.runner.winter")


class WinterCliError(RuntimeError):
    """A ``winter`` invocation against the workspace failed."""


class SubprocessWinterCli:
    """Run ``winter <args>`` with ``workspace_root`` as the resolved workspace root, each call bounded by ``timeout``
    seconds. ``vendored`` when the workspace's own ``tools/winter-cli`` runs ahead of the ``winter`` on ``PATH``."""

    def __init__(self, *, children: IChildProcesses, env: IToolProfile, timeout: float, vendored: bool = True) -> None:
        self._children = children
        self._env = env
        self._timeout = timeout
        self._vendored = vendored

    def run(self, workspace_root: Path, args: Sequence[str]) -> None:
        self._invoke(workspace_root, args)
        _log.info("winter run", workspace_root=str(workspace_root), args=list(args))

    def capture(self, workspace_root: Path, args: Sequence[str]) -> str:
        """Run ``winter <args>`` and return its stdout (e.g. ``capabilities --json``)."""
        return self._invoke(workspace_root, args)

    def _invoke(self, workspace_root: Path, args: Sequence[str]) -> str:
        cli = workspace_root / "tools" / "winter-cli"
        if self._vendored and cli.is_dir():
            cmd = ["uv", "run", "--project", str(cli), "winter", *args]
            return self._run(cmd, cwd=cli, what=f"winter {' '.join(args)}")
        return self._run(["winter", *args], cwd=workspace_root, what=f"winter {' '.join(args)}")

    def _run(self, cmd: list[str], *, cwd: Path, what: str) -> str:
        result = self._children.run(cmd, cwd=cwd, env=self._env.current(), timeout=self._timeout)
        if result.timed_out:
            _log.error("winter timed out", what=what, timeout=self._timeout)
            raise WinterCliError(f"{what} timed out after {self._timeout}s")
        if result.exit_code != 0:
            tail = (result.stderr or result.stdout).strip()[-2000:]
            _log.error("winter failed", what=what, exit_code=result.exit_code, detail=tail)
            raise WinterCliError(f"{what} failed ({result.exit_code}): {tail}")
        return result.stdout
