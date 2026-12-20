"""The hosting area's registrations: its aliases onto the host store adapters and the host hub client it is handed,
its process and runner services, the host's live runner set, and the start failures its reconcile holds."""

from __future__ import annotations

from typing import Any

from winter_fleet.foundation.registry.interface import Lifetime, Ref, Registry, port
from winter_fleet.runner.hosting.join import RunnerJoin
from winter_fleet.runner.hosting.ports import (
    IAdmittedRunners,
    IHostRunnerHub,
    IReadHostedRunnerRepository,
    IReadRunnerNames,
    IWriteAdmittedHubToken,
    IWriteHostedRunnerRepository,
)
from winter_fleet.runner.hosting.reconcile import (
    HostRunnerSet,
    HostRunnerSets,
    RunnerStartFailures,
)
from winter_fleet.runner.hosting.retirement import HubNoticedRetirement, RetirementNotices, hub_noticed_retirement
from winter_fleet.runner.hosting.roster import HostRosterReader, IReadHostRoster


def register_host_store_ports(
    registry: Registry,
    hosted_runners: Ref[IWriteHostedRunnerRepository],
    runner_names: Ref[IReadRunnerNames],
    admitted: Ref[IAdmittedRunners],
    hub_tokens: Ref[IWriteAdmittedHubToken],
) -> None:
    """Alias this area's host ports onto the adapters handed by the process root, and declare the host's roster and
    its join of a runner over them."""
    registry.alias(port(IReadHostedRunnerRepository), hosted_runners)
    registry.alias(port(IWriteHostedRunnerRepository), hosted_runners)
    registry.alias(port(IReadRunnerNames), runner_names)
    registry.alias(port(IAdmittedRunners), admitted)
    registry.alias(port(IWriteAdmittedHubToken), hub_tokens)
    registry.service(RunnerJoin, lifetime=Lifetime.PROCESS)
    roster = registry.service(HostRosterReader, lifetime=Lifetime.PROCESS)
    registry.alias(port(IReadHostRoster), roster)


def register_host_hub_port(registry: Registry, hub: Ref[IHostRunnerHub]) -> None:
    """Alias the runner hub port onto the host hub client handed by the process root."""
    registry.alias(port(IHostRunnerHub), hub)


def register_host_infrastructure(registry: Registry, *, store_hosts: bool) -> None:
    """The host's process services; its start failures answer ``None`` on a host whose tick starts no runner, the
    registered ``RunnerStartFailures`` where ``store_hosts``."""
    registry.service(RetirementNotices, lifetime=Lifetime.PROCESS)
    failures = registry.service(RunnerStartFailures, lifetime=Lifetime.PROCESS)
    registry.service(HostRunnerSets, lifetime=Lifetime.PROCESS)
    registry.factory(host_runner_set, lifetime=Lifetime.PROCESS)
    registry.optional(port(RunnerStartFailures), failures if store_hosts else None, lifetime=Lifetime.PROCESS)


def register_runner_infrastructure(registry: Registry) -> Ref[HubNoticedRetirement]:
    """Each runner's record of its retirement the hub noticed, answering its ``Ref``."""
    return registry.factory(hub_noticed_retirement, lifetime=Lifetime.RUNNER)


def host_runner_set(sets: HostRunnerSets) -> HostRunnerSet[Any, Any, Any]:
    """The host's live runner set, opened by its factory — the set the first root attached to the host scope binds."""
    return sets.open()
