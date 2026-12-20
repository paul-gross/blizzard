"""The environments area's aliases onto the runner store adapters it is handed."""

from __future__ import annotations

from winter_fleet.foundation.registry.interface import Ref, Registry, port
from winter_fleet.runner.environments.recovery import IReadBindingRecoveryRepository, IWriteBindingRecoveryRepository
from winter_fleet.runner.environments.repository import (
    IReadEnvironmentRepository,
    IReadIdentifiedBindings,
    IWriteEnvironmentRepository,
)


def register_runner_store_ports(
    registry: Registry,
    environments: Ref[IWriteEnvironmentRepository],
    recovery: Ref[IWriteBindingRecoveryRepository],
) -> None:
    """Alias this area's runner ports onto the runner's adapters handed by the process root."""
    registry.alias(port(IReadEnvironmentRepository), environments)
    registry.alias(port(IReadIdentifiedBindings), environments)
    registry.alias(port(IWriteEnvironmentRepository), environments)
    registry.alias(port(IReadBindingRecoveryRepository), recovery)
    registry.alias(port(IWriteBindingRecoveryRepository), recovery)
