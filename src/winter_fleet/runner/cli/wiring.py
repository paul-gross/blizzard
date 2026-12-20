"""Worker command registrations over the runner group's borrowed session."""

from winter_fleet.foundation.registry.interface import Lifetime, Registry, port
from winter_fleet.runner.cli.worker_call import WorkerPolicy, WorkerSession
from winter_fleet.runner.cli.worker_dependencies import Heartbeat, hook, operation, worker

SESSION = port(WorkerSession)
POLICY = port(WorkerPolicy)


def register(registry: Registry) -> None:
    registry.context(SESSION, lifetime=Lifetime.COMMAND)
    registry.context(POLICY, lifetime=Lifetime.COMMAND)
    registry.factory(worker, lifetime=Lifetime.COMMAND)
    registry.factory(hook, lifetime=Lifetime.COMMAND)
    registry.factory(operation, lifetime=Lifetime.COMMAND)
    registry.service(Heartbeat, lifetime=Lifetime.COMMAND)
