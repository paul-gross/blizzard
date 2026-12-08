"""The hosting area's registrations: its aliases onto the host store adapters and the host hub client it is handed,
its process and runner services, the host's live runner set, and the start failures its reconcile holds."""

from __future__ import annotations

from typing import Any

from blizzard.foundation.registry.interface import Lifetime, Ref, Registry, port
from blizzard.runner.hosting.ports import (
    IHostRunnerHub,
    IReadHostedRunnerRepository,
    IReadRunnerNames,
    IRunnerAdmissions,
    IWriteHostedRunnerRepository,
)
from blizzard.runner.hosting.reconcile import (
    HostRunnerReconcile,
    HostRunnerRoster,
    HostRunnerSet,
    RunnerStartFailures,
)
from blizzard.runner.hosting.retirement import HubNoticedRetirement, RetirementNotices, hub_noticed_retirement
from blizzard.runner.hosting.roster import HostRosterReader, IReadHostRoster


def register_host_store_ports(
    registry: Registry,
    hosted_runners: Ref[IWriteHostedRunnerRepository],
    runner_names: Ref[IReadRunnerNames],
    admissions: Ref[IRunnerAdmissions],
) -> None:
    """Alias this area's host ports onto the adapters handed by the process root, and declare the host's roster over
    them."""
    registry.alias(port(IReadHostedRunnerRepository), hosted_runners)
    registry.alias(port(IWriteHostedRunnerRepository), hosted_runners)
    registry.alias(port(IReadRunnerNames), runner_names)
    registry.alias(port(IRunnerAdmissions), admissions)
    roster = registry.service(HostRosterReader, lifetime=Lifetime.PROCESS)
    registry.alias(port(IReadHostRoster), roster)


def register_host_hub_port(registry: Registry, hub: Ref[IHostRunnerHub]) -> None:
    """Alias the runner hub port onto the host hub client handed by the process root."""
    registry.alias(port(IHostRunnerHub), hub)


def register_host_infrastructure(registry: Registry) -> None:
    registry.service(RetirementNotices, lifetime=Lifetime.PROCESS)
    registry.service(RunnerStartFailures, lifetime=Lifetime.PROCESS)
    registry.factory(host_runner_set, lifetime=Lifetime.PROCESS)
    registry.factory(reconciled_start_failures, lifetime=Lifetime.PROCESS)


def register_runner_infrastructure(registry: Registry) -> Ref[HubNoticedRetirement]:
    """Each runner's record of its retirement the hub noticed, answering its ``Ref``."""
    return registry.factory(hub_noticed_retirement, lifetime=Lifetime.RUNNER)


def host_maybe_hosted_runners(hosted: IReadHostedRunnerRepository) -> IReadHostedRunnerRepository | None:
    return hosted


def register_served(registry: Registry) -> None:
    """The host's hosted runners as the served app reads them."""
    registry.factory(host_maybe_hosted_runners, lifetime=Lifetime.PROCESS)


def register_store_free(registry: Registry) -> None:
    """Declare the hosted runners' reads ``None`` on a graph with no store."""
    registry.optional(port(IReadHostedRunnerRepository), None, lifetime=Lifetime.PROCESS)


def host_runner_set(roster: HostRunnerRoster) -> HostRunnerSet[Any, Any, Any]:
    """The host's live runner set over its roster — the set the first root attached to the host scope binds."""
    return HostRunnerSet(roster)


def reconciled_start_failures(reconcile: HostRunnerReconcile[Any, Any, Any] | None) -> RunnerStartFailures | None:
    """The runners whose latest start failed — ``None`` on a host whose tick starts no runner."""
    return reconcile.failures if reconcile is not None else None
