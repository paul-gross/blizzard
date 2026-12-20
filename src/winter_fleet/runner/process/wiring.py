"""Production process wiring for runner commands and host infrastructure."""

from dataclasses import dataclass

from winter_fleet.foundation.clock import IMonotonicClock
from winter_fleet.foundation.registry.interface import Lifetime, Registry, port
from winter_fleet.runner.process.check_supervisor import ICheckSupervision
from winter_fleet.runner.process.child_processes import IChildProcesses
from winter_fleet.runner.process.internal.subprocess_child_processes import SubprocessChildProcesses
from winter_fleet.runner.process.probe import IProcessProbe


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


def register_process_probe(registry: Registry) -> None:
    """Declare the ``/proc`` probe once per process, aliased onto its port."""
    from winter_fleet.runner.process.internal.linux_process_probe import LinuxProcessProbe

    probe = registry.service(LinuxProcessProbe, lifetime=Lifetime.PROCESS)
    registry.alias(port(IProcessProbe), probe)


def register_host_infrastructure(registry: Registry) -> None:
    from winter_fleet.runner.process.internal.linux_check_channel import LinuxCheckSupervision

    register_process_probe(registry)
    launch = registry.service(SubprocessChildProcesses, lifetime=Lifetime.PROCESS)
    registry.alias(port(IChildProcesses), launch)
    checks = registry.service(LinuxCheckSupervision, lifetime=Lifetime.PROCESS)
    registry.alias(port(ICheckSupervision), checks)
