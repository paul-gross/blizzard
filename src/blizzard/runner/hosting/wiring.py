"""The hosting area's aliases onto the host store adapters it is handed."""

from __future__ import annotations

from blizzard.foundation.registry.interface import Lifetime, Ref, Registry, port
from blizzard.runner.hosting.ports import IHostRunnerHub, IReadHostedRunnerRepository, IWriteHostedRunnerRepository
from blizzard.runner.hosting.reconcile import RunnerStartFailures
from blizzard.runner.hosting.retirement import HubNoticedRetirement, RetirementNotices, hub_noticed_retirement


def register_host_store_ports(
    registry: Registry,
    hosted_runners: Ref[IWriteHostedRunnerRepository],
) -> None:
    """Alias this area's host ports onto the adapters handed by the process root."""
    registry.alias(port(IReadHostedRunnerRepository), hosted_runners)
    registry.alias(port(IWriteHostedRunnerRepository), hosted_runners)


def register_host_hub_port(registry: Registry, hub: Ref[IHostRunnerHub]) -> None:
    """Alias the runner hub port onto the host hub client handed by the process root."""
    registry.alias(port(IHostRunnerHub), hub)


def register_host_infrastructure(registry: Registry) -> None:
    registry.service(RetirementNotices, lifetime=Lifetime.PROCESS)
    registry.service(RunnerStartFailures, lifetime=Lifetime.PROCESS)


def register_runner_infrastructure(registry: Registry) -> Ref[HubNoticedRetirement]:
    """Each runner's record of its retirement the hub noticed, answering its ``Ref``."""
    return registry.factory(hub_noticed_retirement, lifetime=Lifetime.RUNNER)
