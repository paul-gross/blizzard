"""The usage area's aliases onto the host store adapters it is handed."""

from __future__ import annotations

from winter_fleet.foundation.registry.interface import Ref, Registry, port
from winter_fleet.runner.usage.repository import (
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
