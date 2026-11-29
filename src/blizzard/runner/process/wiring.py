"""Production child-process launcher for runner command composition."""

from dataclasses import dataclass

from blizzard.foundation.clock import IMonotonicClock
from blizzard.foundation.registry.interface import Lifetime, Registry, port
from blizzard.runner.process.child_processes import IChildProcesses
from blizzard.runner.process.internal.subprocess_child_processes import SubprocessChildProcesses


def child_processes(clock: IMonotonicClock) -> IChildProcesses:
    return SubprocessChildProcesses(clock)


@dataclass(frozen=True)
class LauncherOverride:
    children: IChildProcesses | None


LAUNCHER_OVERRIDE = port(LauncherOverride)


def _launcher(override: LauncherOverride, clock: IMonotonicClock) -> IChildProcesses:
    return override.children if override.children is not None else child_processes(clock)


def register(registry: Registry) -> None:
    registry.context(LAUNCHER_OVERRIDE, lifetime=Lifetime.COMMAND)
    registry.factory(_launcher, lifetime=Lifetime.COMMAND)
