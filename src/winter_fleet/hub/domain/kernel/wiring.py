"""The hub kernel's registrations: the mark-icon ports over the adapter the root hands in."""

from __future__ import annotations

from winter_fleet.foundation.registry.interface import Lifetime, Ref, Registry, port
from winter_fleet.hub.domain.kernel.mark_icons import IReadMarkIcons, IWriteMarkIcons
from winter_fleet.hub.tenancy import STORE_UNAVAILABLE

_PORTS = (IReadMarkIcons, IWriteMarkIcons)


def register(registry: Registry, mark_icons: Ref[IWriteMarkIcons]) -> None:
    """Declare the mark-icon ports over ``mark_icons``, once per tenant."""
    for each in _PORTS:
        registry.alias(port(each), mark_icons)


def register_absent(registry: Registry) -> None:
    """Declare the ports absent, for the store-free graph."""
    for missing in _PORTS:
        registry.absent(port(missing), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)
