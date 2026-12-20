"""The loop area's host-free declaration."""

from __future__ import annotations

from winter_fleet.foundation.registry.interface import Lifetime, Registry, unsupplied
from winter_fleet.runner.loop.step_passes import HostPassStepper

#: What answers a resolution of the host pass stepper on an app built without one.
HOST_STEPPER_ABSENT = "host stepper"


def register_host_free(registry: Registry) -> None:
    """Declare the host pass stepper absent, for the host-free graph."""
    registry.factory(unsupplied(HostPassStepper, label=HOST_STEPPER_ABSENT), lifetime=Lifetime.PROCESS)
