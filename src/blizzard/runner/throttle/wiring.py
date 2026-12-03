"""The throttle area's registrations: the subscription floor clear, over the usage-limit store it is handed, and
each runner child's pause service.

The host-free graph declares the clear absent."""

from __future__ import annotations

from blizzard.foundation.registry.interface import Lifetime, Ref, Registry, port
from blizzard.runner.throttle.floor_clear import (
    IRecordSubscriptionFloorClear,
    RunnerFloorClearService,
    SubscriptionFloorClearService,
)
from blizzard.runner.throttle.pause import IReadPauseRepository, IWritePauseRepository, PauseService, pause_service
from blizzard.runner.throttle.usage_limits import (
    IReadRunnerUsageLimitRepository,
    IReadSubscriptionUsageLimitRepository,
    IWriteRunnerUsageLimitRepository,
    IWriteSubscriptionUsageLimitRepository,
)

#: What answers a resolution of the clear on a host with no stores.
SUBSCRIPTION_FLOOR_CLEAR_ABSENT = "subscription floor-clear service"


def register(registry: Registry, usage_limits: Ref[IRecordSubscriptionFloorClear]) -> None:
    """Declare the floor-clear write over ``usage_limits`` and the subscription floor clear, once per host."""
    registry.alias(port(IRecordSubscriptionFloorClear), usage_limits)
    registry.service(SubscriptionFloorClearService, lifetime=Lifetime.PROCESS)


def register_absent(registry: Registry) -> None:
    """Declare the subscription floor clear absent, for the host-free graph."""
    registry.absent(
        port(SubscriptionFloorClearService), lifetime=Lifetime.PROCESS, label=SUBSCRIPTION_FLOOR_CLEAR_ABSENT
    )


def register_runner_services(registry: Registry) -> None:
    """Each runner child's pause service, over its registered pause port, and again as the ``PauseService | None`` a
    route refuses itself."""
    pause = registry.factory(pause_service, lifetime=Lifetime.RUNNER)
    registry.optional(port(PauseService), pause, lifetime=Lifetime.RUNNER)


def register_host_store_ports(
    registry: Registry,
    usage_limits: Ref[IWriteSubscriptionUsageLimitRepository],
) -> None:
    """Alias this area's host ports onto the adapters handed by the process root."""
    registry.alias(port(IReadSubscriptionUsageLimitRepository), usage_limits)
    registry.alias(port(IWriteSubscriptionUsageLimitRepository), usage_limits)


def register_runner_store_ports(
    registry: Registry,
    pause: Ref[IWritePauseRepository],
    usage_limits: Ref[IWriteRunnerUsageLimitRepository],
) -> None:
    """Alias this area's runner ports onto the runner's adapters handed by the process root."""
    registry.alias(port(IReadPauseRepository), pause)
    registry.alias(port(IWritePauseRepository), pause)
    registry.alias(port(IReadRunnerUsageLimitRepository), usage_limits)
    registry.alias(port(IWriteRunnerUsageLimitRepository), usage_limits)


def register_store_free(registry: Registry) -> None:
    """Declare each runner child's pause service and floor clears ``None`` on a graph with no store."""
    registry.optional(port(PauseService), None, lifetime=Lifetime.RUNNER)
    registry.optional(port(RunnerFloorClearService), None, lifetime=Lifetime.RUNNER)
