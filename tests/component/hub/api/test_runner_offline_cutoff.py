"""The runner offline cutoff is a hub setting: an edit through the admin settings API moves a runner's and a host's
online state, and reconnect detection, on the next request with no restart."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

from tests.support.scaffolding import HubHarness, build_hub, emitted_events, seed_runner
from winter_fleet.hub.domain.execution.fleet import FleetService
from winter_fleet.hub.domain.runners.registration import IReadRunnerRegistry

_RUNNER = "runner-a"
_REPORT: dict[str, Any] = {"name": "box", "url": "http://box.local:9000", "workspaces": [], "subscriptions": []}
_WITHIN = timedelta(hours=3, minutes=59)
_PAST = timedelta(hours=4, minutes=1)


def _register_changed(hub: HubHarness) -> bool:
    held = hub.default_adapter(IReadRunnerRegistry).get_runner(_RUNNER)
    assert held is not None
    return hub.default_adapter(FleetService).register(held, "w1").changed


def _report_changed(hub: HubHarness, token: str) -> bool:
    since = max((int(e["id"]) for e in emitted_events(hub)), default=0)
    resp = hub.client.post("/api/fleet/host", json=_REPORT, headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code < 300, resp.text
    return any(e["event"] == "host-changed" for e in emitted_events(hub, since=since))


def _online(hub: HubHarness) -> tuple[bool, bool, str]:
    runners = hub.client.get("/api/runners").json()["runners"]
    hosts = hub.client.get("/api/hosts").json()["hosts"]
    host = next(h for h in hosts if h["host_name"] == "box")
    return (
        next(r["online"] for r in runners if r["runner_id"] == _RUNNER),
        host["online"],
        host["connection"],
    )


def test_an_edited_cutoff_governs_liveness_and_reconnects_on_the_next_request(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, with_settings=True)
    seed_runner(hub, _RUNNER, register=False)
    token = hub.client.post("/api/hosts", json={"name": "box"}).json()["token"]
    assert _register_changed(hub)
    assert _report_changed(hub, token)
    hub.clock.advance(timedelta(minutes=5, seconds=1))
    assert _online(hub) == (False, False, "offline")

    edit = hub.client.patch(
        "/api/admin/settings", headers={"If-Match": "0"}, json={"set": {"runner_offline_after_seconds": 14400}}
    )
    assert edit.status_code == 200, edit.text

    assert _online(hub) == (True, True, "online")
    hub.clock.advance(_WITHIN - timedelta(minutes=5, seconds=1))
    assert _online(hub) == (True, True, "online")
    assert not _register_changed(hub)
    assert not _report_changed(hub, token)

    hub.clock.advance(_PAST)
    assert _online(hub) == (False, False, "offline")
    assert _register_changed(hub)
    assert _report_changed(hub, token)


def test_oversized_cutoff_is_rejected_without_breaking_liveness(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, with_settings=True)
    response = hub.client.patch(
        "/api/admin/settings",
        headers={"If-Match": "0"},
        json={"set": {"runner_offline_after_seconds": 86400000000000}},
    )
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "settings_invalid"
    assert hub.client.get("/api/admin/settings").json()["revision"] == 0
    assert hub.client.get("/api/runners").status_code == 200
    assert hub.client.get("/api/hosts").status_code == 200
