"""The delivery driver's idle interval is read at each wait."""

import asyncio
from unittest.mock import Mock

import pytest

from winter_fleet.foundation.clock import IClock
from winter_fleet.hub.delivery.flow_driver import FlowDriver, FlowLineStores, TickResult


@pytest.mark.asyncio
async def test_each_wait_reads_the_current_tick(monkeypatch: pytest.MonkeyPatch) -> None:
    interval = 2.0
    timeouts: list[float] = []

    shutdown = asyncio.Event()

    async def first(*events: asyncio.Event, timeout: float) -> None:
        nonlocal interval
        timeouts.append(timeout)
        interval = 4.0
        if len(timeouts) == 2:
            shutdown.set()

    monkeypatch.setattr("winter_fleet.hub.delivery.flow_driver._first", first)
    driver = FlowDriver(Mock(spec=FlowLineStores), Mock(spec=IClock), tick=lambda: interval, timer=lambda: 10.5)
    monkeypatch.setattr(driver, "tick", Mock(return_value=TickResult()))
    await driver.run(shutdown)
    assert timeouts == [2.0, 4.0]


@pytest.mark.asyncio
async def test_interval_read_failure_retries_without_stopping_driver(monkeypatch: pytest.MonkeyPatch) -> None:
    timeouts: list[float] = []
    shutdown = asyncio.Event()
    read = Mock(side_effect=[RuntimeError("store unavailable"), 5.0])
    ticks = Mock(return_value=TickResult())

    async def first(*events: asyncio.Event, timeout: float) -> None:
        timeouts.append(timeout)
        if len(timeouts) == 2:
            shutdown.set()

    monkeypatch.setattr("winter_fleet.hub.delivery.flow_driver._first", first)
    driver = FlowDriver(Mock(spec=FlowLineStores), Mock(spec=IClock), tick=read, timer=lambda: 10.0)
    monkeypatch.setattr(driver, "tick", ticks)
    await driver.run(shutdown)
    assert timeouts == [2.0, 5.0]
    assert ticks.call_count == read.call_count == 2


@pytest.mark.asyncio
async def test_slow_interval_read_does_not_block_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    entered, release, timed_out = threading.Event(), threading.Event(), threading.Event()
    shutdown = asyncio.Event()

    def read() -> float:
        entered.set()
        if not release.wait(5):
            timed_out.set()
            raise TimeoutError("test did not release reader")
        return 2.0

    driver = FlowDriver(Mock(spec=FlowLineStores), Mock(spec=IClock), tick=read)
    monkeypatch.setattr(driver, "tick", Mock(return_value=TickResult()))
    task = asyncio.create_task(driver.run(shutdown))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        assert not task.done() and not timed_out.is_set() and not release.is_set()
        shutdown.set()
        await asyncio.wait_for(asyncio.shield(task), 1)
        assert not timed_out.is_set() and not release.is_set()
    finally:
        release.set()
        await asyncio.wait_for(task, 5)


@pytest.mark.asyncio
async def test_wake_advances_while_interval_read_is_blocked(monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    entered, release, timed_out = threading.Event(), threading.Event(), threading.Event()
    shutdown = asyncio.Event()
    loop = asyncio.get_running_loop()
    second_tick = asyncio.Event()
    count = 0
    reads = 0

    def read() -> float:
        nonlocal reads
        reads += 1
        entered.set()
        if not release.wait(5):
            timed_out.set()
            raise TimeoutError("test did not release reader")
        return 2.0

    def tick(*args: object, **kwargs: object) -> TickResult:
        nonlocal count
        count += 1
        if count == 2:
            loop.call_soon_threadsafe(second_tick.set)
        return TickResult()

    driver = FlowDriver(Mock(spec=FlowLineStores), Mock(spec=IClock), tick=read, timer=lambda: 0.0)
    monkeypatch.setattr(driver, "tick", tick)
    monkeypatch.setattr("winter_fleet.hub.delivery.flow_driver.WAKE_FLOOR_SECONDS", 0.0)
    running = asyncio.create_task(driver.run(shutdown))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        assert not timed_out.is_set() and not release.is_set()
        driver.wake()
        await asyncio.wait_for(second_tick.wait(), 1)
        assert not timed_out.is_set() and not release.is_set() and reads == 1
        shutdown.set()
        await asyncio.wait_for(asyncio.shield(running), 1)
    finally:
        release.set()
        await asyncio.wait_for(running, 5)
