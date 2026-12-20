"""The loop's context factory: a runner's long-lived seams, joined to each pass's config as one ``LoopContext``."""

# exemplar: bzh:dependency-injection, bzh:narrow-seams — cut down from ``runner/loop_wiring.py``, registered by
# ``runner/edge_wiring.py``; only the loop driver's providers take the ``RunnerStores`` bundle (typed ``LoopContext``).

from __future__ import annotations

from dataclasses import dataclass

from exemplar.runner.disk.probe import IDiskProbe
from exemplar.runner.loop.context import LoopConfig, LoopContext
from exemplar.runner.stores import RunnerStores
from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.registry.interface import Lifetime, Registry


@dataclass(frozen=True)
class LoopContextFactory:
    """Builds a runner's :class:`LoopContext` per pass; holds nothing a build was given."""

    stores: RunnerStores
    clock: IClock
    disk_probe: IDiskProbe

    def build(self, config: LoopConfig) -> LoopContext:
        return LoopContext(stores=self.stores, clock=self.clock, disk_probe=self.disk_probe, config=config)


def register(registry: Registry) -> None:
    """Declare each runner's loop-context factory."""
    registry.service(LoopContextFactory, lifetime=Lifetime.RUNNER)
