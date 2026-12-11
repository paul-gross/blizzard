"""The environments area's aliases onto the runner store adapters it is handed."""

from __future__ import annotations

from blizzard.foundation.registry.interface import Lifetime, Ref, Registry, port
from blizzard.runner.environments.recovery import IReadBindingRecoveryRepository, IWriteBindingRecoveryRepository
from blizzard.runner.environments.repository import (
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


def served_environments(environments: IReadEnvironmentRepository) -> IReadEnvironmentRepository | None:
    return environments


def register_served(registry: Registry) -> None:
    """Each runner child's environments as the served app reads them."""
    registry.factory(served_environments, lifetime=Lifetime.RUNNER)
