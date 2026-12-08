"""The usage area's aliases onto the host store adapters it is handed."""

from __future__ import annotations

from blizzard.foundation.registry.interface import Lifetime, Ref, Registry, port
from blizzard.runner.store_label import RUNNER_STORE
from blizzard.runner.usage.repository import (
    IReadExternalUsageRepository,
    IReadHostLaneRepository,
    IReadUsageRepository,
    IWriteExternalUsageAttemptRepository,
    IWriteExternalUsageRepository,
    IWriteHostLaneMarkRepository,
    IWriteHostLaneRepository,
    IWriteUsageRepository,
)


def register_host_store_ports(
    registry: Registry,
    external_usage: Ref[IWriteExternalUsageRepository],
    host_lane: Ref[IWriteHostLaneRepository],
) -> None:
    """Alias this area's host ports onto the adapters handed by the process root."""
    registry.alias(port(IReadExternalUsageRepository), external_usage)
    registry.alias(port(IWriteExternalUsageRepository), external_usage)
    registry.alias(port(IReadHostLaneRepository), host_lane)
    registry.alias(port(IWriteHostLaneRepository), host_lane)
    registry.alias(port(IWriteHostLaneMarkRepository), host_lane)


def register_runner_store_ports(
    registry: Registry,
    usage: Ref[IWriteUsageRepository],
    external_usage: Ref[IWriteExternalUsageAttemptRepository],
) -> None:
    """Alias this area's runner ports onto the runner's adapters handed by the process root."""
    registry.alias(port(IReadUsageRepository), usage)
    registry.alias(port(IWriteUsageRepository), usage)
    registry.alias(port(IWriteExternalUsageAttemptRepository), external_usage)


def host_maybe_lane(lane: IReadHostLaneRepository) -> IReadHostLaneRepository | None:
    return lane


def host_maybe_external_usage(usage: IReadExternalUsageRepository) -> IReadExternalUsageRepository | None:
    return usage


def register_served(registry: Registry) -> None:
    """The host's lane and external usage reads as the served app reads them."""
    registry.factory(host_maybe_lane, lifetime=Lifetime.PROCESS)
    registry.factory(host_maybe_external_usage, lifetime=Lifetime.PROCESS)


def register_store_free(registry: Registry) -> None:
    """Declare this area's store ports on a graph with no store: each read absent, each optional read ``None``."""
    registry.absent(port(IReadUsageRepository), lifetime=Lifetime.RUNNER, label=RUNNER_STORE)
    registry.absent(port(IReadExternalUsageRepository), lifetime=Lifetime.PROCESS, label=RUNNER_STORE)
    registry.optional(port(IReadExternalUsageRepository), None, lifetime=Lifetime.PROCESS)
    registry.optional(port(IReadHostLaneRepository), None, lifetime=Lifetime.PROCESS)
