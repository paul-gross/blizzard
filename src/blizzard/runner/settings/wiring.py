"""The settings area's host registrations: its aliases onto the host store adapters it is handed, and the host
record's authoring, present or absent."""

from __future__ import annotations

from blizzard.foundation.registry.interface import Lifetime, Ref, Registry, port
from blizzard.runner.settings.authoring import HostSettingsAuthoring, build_host_settings_authoring
from blizzard.runner.settings.ports import IReadHostSettings, IWriteHostSettings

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


def register_host_store_ports(
    registry: Registry,
    settings: Ref[IWriteHostSettings],
) -> None:
    """Alias this area's host ports onto the adapters handed by the process root."""
    registry.alias(port(IReadHostSettings), settings)
    registry.alias(port(IWriteHostSettings), settings)
