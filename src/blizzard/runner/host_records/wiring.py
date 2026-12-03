"""The host_records area's aliases onto the host store adapters it is handed."""

from __future__ import annotations

from blizzard.foundation.registry.interface import Lifetime, Ref, Registry, port
from blizzard.runner.host_records.ports import (
    IReadHostSubscriptionRecords,
    IReadHostWorkspaceRecords,
    IWriteHostSubscriptionRecords,
    IWriteHostWorkspaceRecords,
)


def register_host_store_ports(
    registry: Registry,
    workspaces: Ref[IWriteHostWorkspaceRecords],
    subscriptions: Ref[IWriteHostSubscriptionRecords],
) -> None:
    """Alias this area's host ports onto the adapters handed by the process root."""
    registry.alias(port(IReadHostWorkspaceRecords), workspaces)
    registry.alias(port(IWriteHostWorkspaceRecords), workspaces)
    registry.alias(port(IReadHostSubscriptionRecords), subscriptions)
    registry.alias(port(IWriteHostSubscriptionRecords), subscriptions)


def host_maybe_workspace_records(records: IReadHostWorkspaceRecords) -> IReadHostWorkspaceRecords | None:
    return records


def host_maybe_subscription_records(records: IReadHostSubscriptionRecords) -> IReadHostSubscriptionRecords | None:
    return records


def register_served(registry: Registry) -> None:
    """The host's workspace and subscription records as the served app reads them."""
    registry.factory(host_maybe_workspace_records, lifetime=Lifetime.PROCESS)
    registry.factory(host_maybe_subscription_records, lifetime=Lifetime.PROCESS)


#: What answers a resolution of this area's store-backed reads on a graph with no store.
RUNNER_STORE = "runner store"


def register_store_free(registry: Registry) -> None:
    """Declare this area's store ports on a graph with no store: each record read absent, or ``None`` optionally."""
    registry.absent(port(IReadHostWorkspaceRecords), lifetime=Lifetime.PROCESS, label=RUNNER_STORE)
    registry.absent(port(IReadHostSubscriptionRecords), lifetime=Lifetime.PROCESS, label=RUNNER_STORE)
    registry.optional(port(IReadHostWorkspaceRecords), None, lifetime=Lifetime.PROCESS)
    registry.optional(port(IReadHostSubscriptionRecords), None, lifetime=Lifetime.PROCESS)
