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
