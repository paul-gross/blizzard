"""Committed settings changes interrupt a timed sweep's old interval."""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tests.support.scaffolding import build_hub, default_tenant, hub_level_connections
from tests.support.tenant_sweeps import landed_hub_ref
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.flags import FlagRegistry
from winter_fleet.foundation.settings_record.vocabulary import Change
from winter_fleet.hub.app import Sweep
from winter_fleet.hub.composition import build_hub_settings
from winter_fleet.hub.config_keys import HUB_REGISTRY
from winter_fleet.hub.domain.chunk.model import WorkItemCloseOutcome
from winter_fleet.hub.domain.sweeps.names import SweepName
from winter_fleet.hub.domain.work_items.closure import CloseDrainSweep
from winter_fleet.hub.process_root import HubProcess
from winter_fleet.hub.settings.footing import HubSettingsFooting
from winter_fleet.hub.settings.pass_config import bind_pass_config
from winter_fleet.hub.settings.source import HubConfigSource


def test_close_retry_base_changes_only_at_the_next_entry(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, with_settings=True)
    assert hub.settings is not None
    tenant = default_tenant(hub.engine)
    delivery = landed_hub_ref(hub, tenant, "ch_retry").delivery
    [intent] = delivery.pending_close_intents()
    delivery.record_work_item_closure(
        intent.chunk_id, pointer=intent.ref, outcome=WorkItemCloseOutcome.FAILED, reason="busy", at=hub.clock.now()
    )
    [failed] = delivery.pending_close_intents()
    process: HubProcess = hub.wired_app.state.hub_process
    source = process.resolver.get(HubConfigSource)
    drain = process.resolver.get(CloseDrainSweep)
    assert source.resolved().sweep_intervals == {
        SweepName.EVENT_DERIVATION: 60,
        SweepName.CLOSE_DRAIN: 60,
        SweepName.TENANT_TEARDOWN: 30,
        SweepName.CADENCE: 60,
    }
    hub.clock.advance(timedelta(seconds=17))
    with bind_pass_config(source.resolved()):
        hub.settings.authoring.apply(
            Change("edit", sets={"sweeps.close_drain.interval_seconds": 17}), if_match=0, door="api", actor="test"
        )
        drain.sweep()
        assert delivery.pending_close_intents() == [failed]
    with bind_pass_config(source.resolved()):
        assert drain.sweep_tenant(tenant) is None
        assert delivery.pending_close_intents() == []


def test_settings_preserve_intervals_beyond_the_float_clock_range(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, with_settings=True)
    assert hub.settings is not None
    hub.settings.authoring.apply(
        Change("edit", sets={"sweeps.cadence.interval_seconds": 10**400}), if_match=0, door="api", actor="test"
    )
    process: HubProcess = hub.wired_app.state.hub_process
    assert process.resolver.get(HubConfigSource).resolved().sweep_intervals[SweepName.CADENCE] == 10**400


@pytest.mark.parametrize(
    "name", [SweepName.EVENT_DERIVATION, SweepName.CLOSE_DRAIN, SweepName.TENANT_TEARDOWN, SweepName.CADENCE]
)
async def test_committed_interval_reschedules_the_current_and_following_wait(tmp_path: Path, name: SweepName) -> None:
    hub = build_hub(tmp_path, with_settings=True)
    assert hub.settings is not None
    key = f"sweeps.{name}.interval_seconds"
    hub.settings.authoring.apply(Change("edit", sets={key: 300}), if_match=0, door="api", actor="test")
    timed = next(s for s in Sweep.all(hub.wired_app) if s.config_name == name)
    loop = asyncio.get_running_loop()
    passes: asyncio.Queue[float] = asyncio.Queue()
    waiting = asyncio.Event()
    ticks = 0

    def timer() -> float:
        nonlocal ticks
        ticks += 1
        if ticks == 3:  # pass start, pass end, then the start of the first wait
            waiting.set()
        return time.monotonic()

    def record() -> None:
        loop.call_soon_threadsafe(passes.put_nowait, time.monotonic())

    # Pin the first wait so random jitter cannot cause an early second pass.
    sweep = replace(timed, reconciler=record, jitter_seconds=300, timer=timer)
    task = asyncio.create_task(sweep.run())
    try:
        first = await asyncio.wait_for(passes.get(), 3)
        await asyncio.wait_for(waiting.wait(), 3)
        hub.settings.authoring.apply(Change("edit", sets={key: 1}), if_match=1, door="api", actor="test")
        second = await asyncio.wait_for(passes.get(), 3)
        third = await asyncio.wait_for(passes.get(), 3)
        assert 0.8 <= second - first < 3
        assert 0.8 <= third - second < 3
    finally:
        sweep.shutdown.set()
        await asyncio.wait_for(task, 2)


async def test_committed_shorter_interval_wakes_an_existing_wait(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    footing = HubSettingsFooting(tmp_path, None, None, False, FlagRegistry(), False, HUB_REGISTRY, {})
    settings = build_hub_settings(
        hub_level_connections(hub.engine), FixedClock(datetime(2026, 1, 1, tzinfo=UTC)), footing
    )
    settings.authoring.apply(
        Change("edit", sets={"annotation_interval_seconds": 3600}), if_match=0, door="api", actor="test"
    )
    loop = asyncio.get_running_loop()
    waiting, second = asyncio.Event(), asyncio.Event()
    calls = 0
    pass_times: list[float] = []

    def reconcile() -> None:
        nonlocal calls
        calls += 1
        pass_times.append(time.monotonic())
        if calls == 2:
            loop.call_soon_threadsafe(second.set)

    ticks = 0

    def timer() -> float:
        nonlocal ticks
        ticks += 1
        if ticks == 3:
            waiting.set()
        return time.monotonic()

    shutdown = asyncio.Event()
    sweep = Sweep(
        SweepName.FORGE_STATUS,
        reconcile,
        3600,
        shutdown,
        timer=timer,
        live_interval=lambda: footing.resolve(settings.reader.snapshot().entries).annotation_interval_seconds,
        subscribe=settings.authoring.subscribe,
        interval_key="annotation_interval_seconds",
    )
    task = asyncio.create_task(sweep.run())
    try:
        await asyncio.wait_for(waiting.wait(), 2)
        settings.authoring.apply(
            Change("edit", sets={"annotation_interval_seconds": 1}), if_match=1, door="api", actor="test"
        )
        await asyncio.wait_for(second.wait(), 3)
        assert 0.8 <= pass_times[1] - pass_times[0] < 3
    finally:
        shutdown.set()
        await task
