"""The hosted delivery driver's interval follows the stored hub setting."""

import asyncio
from pathlib import Path
from unittest.mock import Mock

import pytest

from blizzard.hub.composition import build_flow_driver
from blizzard.hub.delivery.flow_driver import TickResult
from tests.support.scaffolding import build_hub


@pytest.mark.asyncio
async def test_delivery_tick_seconds_reaches_each_built_driver_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = build_hub(tmp_path, with_settings=True)
    client = hub.client
    path = "/api/admin/settings"
    row = next(row for row in client.get(path).json()["settings"] if row["key"] == "delivery_tick_seconds")
    assert (row["value"], row["default"], row["source"]) == (2.0, 2.0, "default")
    for invalid in (0, -1, True, "bad"):
        response = client.post(path + "/apply", json={"delivery_tick_seconds": invalid})
        assert response.status_code == 422
    shutdown = asyncio.Event()
    timeouts: list[float] = []

    async def first(*events: asyncio.Event, timeout: float) -> None:
        timeouts.append(timeout)
        if len(timeouts) == 1:
            assert client.post(path + "/apply", json={"delivery_tick_seconds": 4.5}).status_code == 200
        else:
            shutdown.set()

    monkeypatch.setattr("blizzard.hub.delivery.flow_driver._first", first)
    driver = build_flow_driver(hub.process)
    monkeypatch.setattr(driver, "_timer", lambda: 10.0)
    monkeypatch.setattr(driver, "tick", Mock(return_value=TickResult()))
    await driver.run(shutdown)
    assert timeouts == [2.0, 4.5]


def test_blocked_interval_reader_cannot_hold_process_shutdown() -> None:
    import subprocess
    import sys
    import textwrap

    script = textwrap.dedent("""
        import asyncio
        import threading
        from unittest.mock import Mock
        from blizzard.foundation.clock import IClock
        from blizzard.hub.delivery.flow_driver import FlowDriver, FlowLineStores, TickResult

        entered = threading.Event()
        never = threading.Event()
        def read():
            entered.set()
            never.wait()
            return 2.0

        async def main():
            driver = FlowDriver(Mock(spec=FlowLineStores), Mock(spec=IClock), tick=read)
            driver.tick = Mock(return_value=TickResult())
            shutdown = asyncio.Event()
            running = asyncio.create_task(driver.run(shutdown))
            while not entered.is_set():
                await asyncio.sleep(0.001)
            shutdown.set()
            await asyncio.wait_for(running, 1)
            print("driver stopped with reader blocked", flush=True)

        asyncio.run(main())
        print("event loop closed", flush=True)
    """)
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=10, check=True)
    assert result.stdout.splitlines() == ["driver stopped with reader blocked", "event loop closed"]
