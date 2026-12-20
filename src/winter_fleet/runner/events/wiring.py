"""The events area's host-free declaration."""

from __future__ import annotations

from winter_fleet.foundation.registry.interface import Lifetime, Registry, unsupplied
from winter_fleet.runner.events.broker import EventBroker


def register_host_free(registry: Registry) -> None:
    """Declare the host's event broker ``None``, for the host-free graph."""
    registry.factory(unsupplied(EventBroker | None), lifetime=Lifetime.PROCESS)
