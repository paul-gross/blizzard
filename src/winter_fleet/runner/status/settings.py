"""The settings the runner's status reports, as one snapshot (``bzh:domain-core``)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import tzinfo

from winter_fleet.foundation.roles import domain_model
from winter_fleet.runner.hub.client import BindingDeclaration
from winter_fleet.runner.throttle.settings import ThrottleSettings

__all__ = ["StatusSettings"]


@domain_model
@dataclass(frozen=True)
class StatusSettings:
    """The settings in force one status summary reports. It satisfies the throttle gate's ``GateConfig``, so the
    verdict and the throttle settings reported beside it come from the same snapshot."""

    bindings: tuple[BindingDeclaration, ...]
    agents: int
    gates: tuple[str, ...]
    #: The projects the runner is configured to serve; ``None`` configures none.
    projects: tuple[str, ...] | None
    #: The slug of the declared subscription the runner spends; ``None`` names none.
    subscription: str | None
    throttle: ThrottleSettings | None
    host_zone: tzinfo
