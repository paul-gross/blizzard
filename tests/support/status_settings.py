"""A fixed :class:`StatusSettings` source for a status service built outside a runner."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC

from winter_fleet.runner.hub.client import BindingDeclaration
from winter_fleet.runner.status.settings import StatusSettings


def fixed_status_settings(
    *,
    bindings: tuple[BindingDeclaration, ...] = (),
    agents: int = 0,
    gates: tuple[str, ...] = (),
    projects: tuple[str, ...] | None = None,
) -> Callable[[], StatusSettings]:
    """Settings that never move, with no subscription or throttle declared."""
    settings = StatusSettings(
        bindings=bindings,
        agents=agents,
        gates=gates,
        projects=projects,
        subscription=None,
        throttle=None,
        host_zone=UTC,
    )
    return lambda: settings
