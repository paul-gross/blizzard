"""The runner's real launch seam and tool profile, for tests that launch a real child through a runner adapter.

Each helper reads the daemon env when called, so a test's ``monkeypatch.setenv`` lands before the profile is built."""

from __future__ import annotations

import contextlib
import os
from pathlib import Path

from winter_fleet.foundation.clock import SystemMonotonicClock
from winter_fleet.runner.config import DEFAULT_WINTER_TIMEOUT_SECONDS
from winter_fleet.runner.environments.checks import ICheckInspection
from winter_fleet.runner.environments.factory import WorkspaceLaunch, check_inspection
from winter_fleet.runner.environments.internal.basic_provider import CLONE_TIMEOUT
from winter_fleet.runner.environments.internal.git import SubprocessEnvGit
from winter_fleet.runner.environments.internal.winter_cli import SubprocessWinterCli
from winter_fleet.runner.harness.internal.version_probe import VersionProbe
from winter_fleet.runner.process.check_supervisor import CheckSupervisor
from winter_fleet.runner.process.child_env import AllowlistedEnv, ChildEnv
from winter_fleet.runner.process.internal.linux_check_channel import LinuxCheckSupervision
from winter_fleet.runner.process.internal.subprocess_child_processes import SubprocessChildProcesses

#: The seam's one driver; stateless, so every test shares it.
CHILDREN = SubprocessChildProcesses(SystemMonotonicClock())


def tool_env() -> ChildEnv:
    """The tool profile with no operator passthrough."""
    return AllowlistedEnv.of(()).tool()


def workspace_launch() -> WorkspaceLaunch:
    """A workspace binding's launch over the real driver and :func:`tool_env`."""
    return WorkspaceLaunch(children=CHILDREN, env=tool_env())


def version_probe() -> VersionProbe:
    """The harness version probe over the real driver and :func:`tool_env`."""
    return VersionProbe(CHILDREN, tool_env())


def env_git(timeout: float = CLONE_TIMEOUT) -> SubprocessEnvGit:
    """The workspace bindings' git over the real driver and :func:`tool_env`, at the basic binding's bound."""
    return SubprocessEnvGit(children=CHILDREN, env=tool_env(), timeout=timeout)


def winter_cli(*, vendored: bool = True) -> SubprocessWinterCli:
    """The winter binding's CLI over the real driver and :func:`tool_env`, at an unset key's bound."""
    return SubprocessWinterCli(
        children=CHILDREN, env=tool_env(), timeout=DEFAULT_WINTER_TIMEOUT_SECONDS, vendored=vendored
    )


def wait_for_exit(pid: int) -> None:
    """Block until the spawned child ``pid`` has exited.

    The adapter hands back a pid, not the ``Popen`` that launched it, so the launching ``Popen`` is garbage-collected
    while the child runs and lands on ``subprocess``'s private list of unreaped children. Any later ``Popen`` in the
    same process, from another test or thread, reaps it. Our wait then finds no child, which means it already exited."""
    with contextlib.suppress(ChildProcessError):
        os.waitpid(pid, 0)


CHECKS = LinuxCheckSupervision(CHILDREN, SystemMonotonicClock())


def supervisor_for(receipt: Path) -> CheckSupervisor:
    return CheckSupervisor(CHECKS.channel(receipt, tool_env()))


def inspection() -> ICheckInspection:
    return check_inspection(workspace_launch())
