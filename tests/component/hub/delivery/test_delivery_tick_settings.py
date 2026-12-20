"""The hosted delivery driver's interval follows the stored hub setting."""

import asyncio
from pathlib import Path
from unittest.mock import Mock

import pytest

from tests.support.scaffolding import build_hub
from winter_fleet.hub.composition import build_flow_driver
from winter_fleet.hub.delivery.flow_driver import TickResult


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

    monkeypatch.setattr("winter_fleet.hub.delivery.flow_driver._first", first)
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
        from winter_fleet.foundation.clock import IClock
        from winter_fleet.hub.delivery.flow_driver import FlowDriver, FlowLineStores, TickResult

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


@pytest.mark.asyncio
async def test_blocked_driver_reader_does_not_block_sweep_or_shutdown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading
    from typing import cast

    from winter_fleet.hub.app import Sweep
    from winter_fleet.hub.domain.sweeps.names import SweepName
    from winter_fleet.hub.settings.model import IReadHubSettings
    from winter_fleet.hub.settings.source import HubConfigSource

    hub = build_hub(tmp_path, with_settings=True)
    assert hub.settings is not None
    store = cast("IReadHubSettings", hub.settings.store)
    revision = store.revision
    entered, release, timed_out = threading.Event(), threading.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    swept = asyncio.Event()

    def blocking_revision() -> int:
        if threading.current_thread().name == "flow-interval-read":
            entered.set()
            if not release.wait(5):
                timed_out.set()
                raise TimeoutError("reader not released")
        return revision()

    monkeypatch.setattr(store, "revision", blocking_revision)
    shutdown = asyncio.Event()
    driver = build_flow_driver(hub.process)
    monkeypatch.setattr(driver, "tick", Mock(return_value=TickResult()))
    source = hub.process.resolver.get(HubConfigSource)
    sweep = Sweep(
        SweepName.FORGE_STATUS, lambda: loop.call_soon_threadsafe(swept.set), 30, shutdown, pass_config=source.resolved
    )
    driving = asyncio.create_task(driver.run(shutdown))
    sweeping: asyncio.Task[None] | None = None
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        sweeping = asyncio.create_task(sweep.run())
        await asyncio.wait_for(swept.wait(), 2)
        assert not timed_out.is_set() and not release.is_set()
        shutdown.set()
        await asyncio.wait_for(asyncio.gather(driving, sweeping), 2)
        assert not timed_out.is_set() and not release.is_set()
    finally:
        release.set()
        shutdown.set()
        await asyncio.gather(driving, *([sweeping] if sweeping else []))
        # Shutdown leaves the reader running, so wait for it here before teardown checks that the store is closed.
        for reader in [thread for thread in threading.enumerate() if thread.name == "flow-interval-read"]:
            await asyncio.to_thread(reader.join, 5)
            assert not reader.is_alive()
