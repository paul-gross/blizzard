"""Git adapter for the selftest scratch-repo seam (package-private).

All git and filesystem usage for the selftest's scratch repo is confined here (``bzh:pluggable-seams``), each ``git``
launched through the seam under the tool profile: a real ``tempfile`` directory, ``git init``-ed and seeded with one
baseline commit, torn down on context-manager exit.
"""

from __future__ import annotations

import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from winter_fleet.foundation.logging import get_logger
from winter_fleet.runner.process.child_env import IToolProfile
from winter_fleet.runner.process.child_processes import IChildProcesses
from winter_fleet.runner.selftest.scratch_git import IScratchGit, ScratchRepo

_log = get_logger("winter_fleet.runner.selftest")

# Bounds each scratch git call: a wedged git fails the selftest rather than hanging it.
_SCRATCH_GIT_TIMEOUT_SECONDS = 30.0


class ScratchGitError(RuntimeError):
    """A git operation against the selftest's scratch repo failed."""


class SubprocessScratchGit:
    """Mint a throwaway, single-commit git repo under a real temp dir, via the ``git`` CLI."""

    def __init__(self, children: IChildProcesses, env: IToolProfile) -> None:
        self._children = children
        self._env = env

    @contextmanager
    def new_scratch_repo(self) -> Generator[ScratchRepo, None, None]:
        with tempfile.TemporaryDirectory(prefix="winter-fleet-selftest-") as tmp:
            workdir = Path(tmp)
            self._git(workdir, "init", "-q", "-b", "main")
            self._git(workdir, "config", "user.email", "selftest@winter-fleet.local")
            self._git(workdir, "config", "user.name", "winter-fleet selftest")
            (workdir / "README.md").write_text("runner selftest scratch repo\n")
            self._git(workdir, "add", "README.md")
            self._git(workdir, "commit", "-q", "-m", "selftest: scratch repo baseline")
            yield ScratchRepo(workdir=str(workdir))

    def commit_count(self, workdir: str) -> int:
        out = self._git(Path(workdir), "rev-list", "--count", "HEAD")
        try:
            return int(out.strip())
        except ValueError:
            return 0

    def _git(self, cwd: Path, *args: str) -> str:
        result = self._children.run(
            ["git", "-C", str(cwd), *args], cwd=None, env=self._env.current(), timeout=_SCRATCH_GIT_TIMEOUT_SECONDS
        )
        if result.timed_out:
            _log.error("git timed out", args=list(args), cwd=str(cwd), timeout=_SCRATCH_GIT_TIMEOUT_SECONDS)
            raise ScratchGitError(f"git {' '.join(args)} timed out in {cwd} after {_SCRATCH_GIT_TIMEOUT_SECONDS}s")
        if result.exit_code != 0:
            detail = (result.stderr or result.stdout).strip()
            _log.error("git failed", args=list(args), cwd=str(cwd), detail=detail)
            raise ScratchGitError(f"git {' '.join(args)} failed in {cwd}: {detail}")
        return result.stdout


_scratch_git_conforms: type[IScratchGit] = SubprocessScratchGit
