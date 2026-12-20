"""The loop's context factory: what its registration resolves, and what each build hands out (unit tier)."""

# exemplar: bzh:dependency-injection — the registration is proved over borrowed values, with no host opened.

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from exemplar.runner import loop_wiring
from exemplar.runner.disk import wiring as disk
from exemplar.runner.disk.model import DiskBrakeFact
from exemplar.runner.loop.context import LoopConfig
from exemplar.runner.stores import RunnerStores
from tests.support.container_guards import graph_builds
from winter_fleet.foundation.clock import FixedClock, IClock
from winter_fleet.foundation.registry.interface import Lifetime, port
from winter_fleet.foundation.registry.internal.recording import RecordingRegistry
from winter_fleet.foundation.registry.internal.translation import HOST_LIFETIMES
from winter_fleet.foundation.registry.scopes import ScopeValues, supply
from winter_fleet.runner.config import RunnerConfig

_NOW = datetime(2026, 10, 15, 12, 0, 0, tzinfo=UTC)


class _NoBrake:
    def latest(self) -> DiskBrakeFact | None:
        return None

    def record(self, fact: DiskBrakeFact) -> None:
        raise NotImplementedError


class _RoomyDisk:
    def free_bytes(self, path: Path) -> int:
        return 2**40


def test_each_build_joins_the_factory_seams_to_that_passes_config() -> None:
    stores, clock, probe = RunnerStores(disk_brake=_NoBrake()), FixedClock(_NOW), _RoomyDisk()
    factory = loop_wiring.LoopContextFactory(stores, clock, probe)
    first, second = (LoopConfig(spawn_root=Path("/ws"), disk_floor_bytes=floor) for floor in (1, 2))

    built = [factory.build(first), factory.build(second)]

    assert [context.config for context in built] == [first, second]
    assert all(context.disk_probe is probe and context.stores is stores for context in built)


def test_the_factory_registers_over_the_disk_areas_probe() -> None:
    registry = RecordingRegistry()
    registry.context(port(RunnerStores), lifetime=Lifetime.RUNNER)
    registry.context(port(IClock), lifetime=Lifetime.PROCESS)
    registry.context(port(RunnerConfig), lifetime=Lifetime.PROCESS)
    disk.register(registry)
    loop_wiring.register(registry)
    values = ScopeValues(
        (
            supply(port(IClock), FixedClock(_NOW)),
            supply(port(RunnerConfig), RunnerConfig(root=Path("/ws"), db_url="sqlite://")),
        )
    )

    assert graph_builds(registry, HOST_LIFETIMES, values) == []
