"""The host's invariant check over the runner-store checker."""

from winter_fleet.foundation.registry.interface import Lifetime, Ref, Registry, ServiceAbsent, port, unsupplied
from winter_fleet.runner.status.invariants import HostInvariantCheck, IRunnerInvariantChecker
from winter_fleet.runner.status.view import RunnerStatusService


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


def app_runner_status(status: RunnerStatusService | None) -> RunnerStatusService:
    """A host-free runner child's status service; absent without one."""
    if status is None:
        raise ServiceAbsent(RUNNER_STATUS_ABSENT)
    return status


#: What answers a resolution of a host-free runner child's status service on an app that holds none.
RUNNER_STATUS_ABSENT = "runner status service"


def register_served(registry: Registry) -> None:
    """Each runner child's status service as the served app reads it."""
    registry.factory(served_runner_status, lifetime=Lifetime.RUNNER)


def register_host_free(registry: Registry) -> None:
    """Declare the invariant check absent and each runner child's status service ``None``, for the host-free
    graph."""
    registry.factory(unsupplied(HostInvariantCheck, label=HOST_INVARIANTS_ABSENT), lifetime=Lifetime.PROCESS)
    registry.factory(unsupplied(RunnerStatusService | None), lifetime=Lifetime.RUNNER)
    registry.factory(app_runner_status, lifetime=Lifetime.RUNNER)
