"""The host's invariant check over the runner-store checker."""

from blizzard.foundation.registry.interface import Lifetime, Ref, Registry, ServiceAbsent, port
from blizzard.runner.status.invariants import HostInvariantCheck, IRunnerInvariantChecker
from blizzard.runner.status.view import RunnerStatusService


def register_invariant_port(registry: Registry, checker: Ref[IRunnerInvariantChecker]) -> None:
    """Alias the checker port onto ``checker``."""
    registry.alias(port(IRunnerInvariantChecker), checker)


def register_host_infrastructure(registry: Registry, checker: Ref[IRunnerInvariantChecker]) -> None:
    register_invariant_port(registry, checker)
    registry.service(HostInvariantCheck, lifetime=Lifetime.PROCESS)


#: What answers a resolution of the invariant check on an app handed none.
HOST_INVARIANTS_ABSENT = "host invariant check"


def served_runner_status(status: RunnerStatusService) -> RunnerStatusService | None:
    return status


def borrowed_host_invariants(check: HostInvariantCheck | None) -> HostInvariantCheck:
    """The invariant check an app built without a host root is handed; absent without one."""
    if check is None:
        raise ServiceAbsent(HOST_INVARIANTS_ABSENT)
    return check


def register_served(registry: Registry) -> None:
    """Each runner child's status service as the served app reads it."""
    registry.factory(served_runner_status, lifetime=Lifetime.RUNNER)


def register_borrowed(registry: Registry) -> None:
    """The invariant check an app built without a host root is handed, absent without one."""
    registry.factory(borrowed_host_invariants, lifetime=Lifetime.PROCESS)
