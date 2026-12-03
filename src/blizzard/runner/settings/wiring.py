"""The settings area's host registrations: its aliases onto the host store adapters it is handed, and the host
record's authoring, present or absent."""

from __future__ import annotations

from blizzard.foundation.registry.interface import Lifetime, Ref, Registry, port, unsupplied
from blizzard.runner.settings.authoring import (
    HostSettingsAuthoring,
    RunnerSettingsAuthoring,
    build_host_settings_authoring,
)
from blizzard.runner.settings.ports import (
    IApplyHostSettings,
    IApplySettingsRecord,
    IReadHostPassSnapshot,
    IReadHostSettings,
    IReadRunnerSettings,
    IRunnerSettingsRecord,
    IWriteHostSettings,
    IWriteRunnerSettings,
)

#: What answers a resolution of the authoring on a host that serves no settings.
HOST_SETTINGS_AUTHORING_ABSENT = "host settings authoring"


def register_authoring(registry: Registry) -> None:
    """Declare the host record's one write path, once per host."""
    authoring = registry.factory(build_host_settings_authoring, lifetime=Lifetime.PROCESS)
    registry.optional(port(HostSettingsAuthoring), authoring, lifetime=Lifetime.PROCESS)


def register_authoring_absent(registry: Registry) -> None:
    """Declare the host record's write path absent, for a host that serves no settings."""
    registry.absent(port(HostSettingsAuthoring), lifetime=Lifetime.PROCESS, label=HOST_SETTINGS_AUTHORING_ABSENT)
    registry.optional(port(HostSettingsAuthoring), None, lifetime=Lifetime.PROCESS)


def register_authoring_none(registry: Registry) -> None:
    """Declare the host record's and each runner's write paths ``None``, for the host-free graph, whose routes refuse
    them by name."""
    registry.optional(port(HostSettingsAuthoring), None, lifetime=Lifetime.PROCESS)
    registry.factory(unsupplied(RunnerSettingsAuthoring | None), lifetime=Lifetime.RUNNER)


def register_host_store_ports(
    registry: Registry,
    settings: Ref[IWriteHostSettings],
    pass_snapshot: Ref[IReadHostPassSnapshot],
) -> None:
    """Alias this area's host ports onto the adapters handed by the process root."""
    registry.alias(port(IReadHostSettings), settings)
    registry.alias(port(IWriteHostSettings), settings)
    registry.alias(port(IReadHostPassSnapshot), pass_snapshot)


def register_runner_store_ports(
    registry: Registry,
    settings: Ref[IRunnerSettingsRecord],
) -> None:
    """Alias this area's runner ports onto the runner's adapters handed by the process root."""
    registry.alias(port(IReadRunnerSettings), settings)
    registry.alias(port(IWriteRunnerSettings), settings)
    registry.alias(port(IApplySettingsRecord), settings)


def register_apply_unit(registry: Registry, unit: Ref[IApplyHostSettings]) -> None:
    """Alias the host settings document's unit of work onto the adapter handed by the process root."""
    registry.alias(port(IApplyHostSettings), unit)
