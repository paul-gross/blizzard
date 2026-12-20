"""The shared CLI area's registrations: the borrowed values a command's requests are made with."""

from __future__ import annotations

from winter_fleet.cli.collaborators import ClientFactory
from winter_fleet.cli.operator_trace import ITraceHeaders
from winter_fleet.foundation.clock import IClock, IMonotonicClock
from winter_fleet.foundation.registry.interface import Lifetime, Registry, port

#: The carrier's HTTP client factory.
CLIENT_FACTORY = port(ClientFactory)
#: The trace headers of the operator span the command's group opened.
TRACE_HEADERS = port(ITraceHeaders)
#: The carrier's wall clock.
WALL_CLOCK = port(IClock)
#: The carrier's monotonic clock.
MONOTONIC_CLOCK = port(IMonotonicClock)


def register(registry: Registry) -> None:
    """Declare the borrowed client factory, trace headers and clocks, none closed by the command."""
    registry.context(CLIENT_FACTORY, lifetime=Lifetime.COMMAND)
    registry.context(TRACE_HEADERS, lifetime=Lifetime.COMMAND)
    registry.context(WALL_CLOCK, lifetime=Lifetime.COMMAND)
    registry.context(MONOTONIC_CLOCK, lifetime=Lifetime.COMMAND)
