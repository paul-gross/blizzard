"""Local check evidence. Unlike preparation, a Git warning means inspection was incomplete."""

import os
from pathlib import Path

from blizzard.runner.environments.factory import WorkspaceLaunch
from blizzard.runner.environments.internal.git import ENV_GIT_TIMEOUT


class LocalCheckInspection:
    def __init__(self, launch: WorkspaceLaunch) -> None:
        self._launch = launch
        self.profile = launch.env

    def directory(self, path: Path) -> tuple[int, int]:
        if path.resolve(strict=True) != path or not path.is_dir() or not os.access(path, os.R_OK | os.X_OK):
            raise RuntimeError(f"{path.name}: invalid check path")
        info = path.stat()
        return info.st_dev, info.st_ino

    def verify_workspace(self, root: Path, acquired: str) -> None:
        if root != Path(acquired).resolve(strict=True):
            raise ValueError("provider workspace differs from acquired workdir")

    def git(self, root: Path, *args: str) -> str:
        env = (
            self.profile.current()
            .for_check()
            .adding({"GIT_OPTIONAL_LOCKS": "0", "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"})
        )
        result = self._launch.children.run(
            ["git", "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false", *args],
            cwd=root,
            env=env,
            timeout=ENV_GIT_TIMEOUT,
        )
        if result.exit_code != 0 or result.stderr or result.timed_out:
            raise RuntimeError(f"{root.name}: git {args[0]} failed or produced a warning")
        return result.stdout if args[0] == "status" else result.stdout.removesuffix("\n")
