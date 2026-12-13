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
