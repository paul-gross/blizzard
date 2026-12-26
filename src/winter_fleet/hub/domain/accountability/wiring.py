"""The accountability area's registrations: the act repository's read and write ports over the adapter it is handed.

The area names no adapter. The store-free graph declares each port absent."""

from __future__ import annotations

from winter_fleet.foundation.registry.interface import Lifetime, Ref, Registry, port
from winter_fleet.hub.domain.accountability.ports import IReadActRepository, IWriteActRepository
from winter_fleet.hub.tenancy import STORE_UNAVAILABLE


def register(registry: Registry, *, acts: Ref[IWriteActRepository]) -> None:
    """Declare the act ports over the adapter handed in, once per tenant."""
    registry.alias(port(IReadActRepository), acts)
    registry.alias(port(IWriteActRepository), acts)


def register_absent(registry: Registry) -> None:
    """Declare the area's ports absent, for the store-free graph."""
    for missing in (IReadActRepository, IWriteActRepository):
        registry.absent(port(missing), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)
