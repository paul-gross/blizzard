"""The delivery driver's idle interval is read at each wait."""

import asyncio
from unittest.mock import Mock

import pytest

from blizzard.foundation.clock import IClock
from blizzard.hub.delivery.flow_driver import FlowDriver, FlowLineStores, TickResult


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

    monkeypatch.setattr("blizzard.hub.delivery.flow_driver._first", first)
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

    monkeypatch.setattr("blizzard.hub.delivery.flow_driver._first", first)
    driver = FlowDriver(Mock(spec=FlowLineStores), Mock(spec=IClock), tick=read, timer=lambda: 10.0)
    monkeypatch.setattr(driver, "tick", ticks)
    await driver.run(shutdown)
    assert timeouts == [2.0, 5.0]
    assert ticks.call_count == read.call_count == 2


@pytest.mark.asyncio
async def test_slow_interval_read_does_not_block_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    entered, release = threading.Event(), threading.Event()
    shutdown = asyncio.Event()

    def read() -> float:
        entered.set()
        if not release.wait(5):
            raise TimeoutError("test did not release reader")
        return 2.0

    driver = FlowDriver(Mock(spec=FlowLineStores), Mock(spec=IClock), tick=read)
    monkeypatch.setattr(driver, "tick", Mock(return_value=TickResult()))
    task = asyncio.create_task(driver.run(shutdown))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        assert not task.done()
        shutdown.set()
    finally:
        release.set()
        await asyncio.wait_for(task, 5)
