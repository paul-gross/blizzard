"""The loop's context factory: a runner's long-lived seams, joined to each pass's config as one ``LoopContext``."""

# exemplar: bzh:dependency-injection, bzh:narrow-seams — cut down from ``runner/loop_wiring.py``, whose factory and
# stepper the edge registrar ``runner/edge_wiring.py`` registers and whose ``build`` takes more of each pass's values.
# The loop driver's providers are the only registered ones that take the ``RunnerStores`` bundle: they assemble the
# typed driver context ``LoopContext``; every other provider takes the narrow ports it reads.

from __future__ import annotations

from dataclasses import dataclass

from blizzard.foundation.clock import IClock
from blizzard.foundation.registry.interface import Lifetime, Registry
from exemplar.runner.disk.probe import IDiskProbe
from exemplar.runner.loop.context import LoopConfig, LoopContext
from exemplar.runner.stores import RunnerStores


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
