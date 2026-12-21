"""The version handshake at the hub (component tier), a hub at ``0.7`` under ``floor = "0.6"``."""

from __future__ import annotations

from pathlib import Path

import httpx2
import pytest

from tests.support.scaffolding import HubHarness, build_hub, seed_runner
from winter_fleet.hub.cli.runtime import packaged_version_window
from winter_fleet.wire.runner import RUNNER_VERSION, RunnerVersionProblem

#: Satisfies a chunk with no declared harness preference, so an admitted runner's claim is won.
_CAPABILITIES = [{"harness_id": "claude", "default": True}]


def _hub(tmp_path: Path) -> HubHarness:
    return build_hub(tmp_path, hub_version="0.7", version_window=packaged_version_window())


def _register(hub: HubHarness, runner_id: str, version: str | None) -> httpx2.Response:
    body: dict[str, object] = {"runner_id": runner_id, "workspace_id": "w1", "capabilities": _CAPABILITIES}
    if version is not None:
        body["version"] = version
    return hub.client.post("/api/fleet/runners", json=body)


def _standings(hub: HubHarness) -> dict[str, tuple[str | None, str | None, str | None]]:
    runners = hub.client.get("/api/runners").json()["runners"]
    return {r["runner_id"]: (r["version"], r["version_standing"], r["version_refusal"]) for r in runners}


@pytest.mark.parametrize("version", ["0.5.0", "0.5.4"])
def test_a_runner_below_the_floor_is_refused_too_old_naming_both_versions_and_the_floor(
    tmp_path: Path, version: str
) -> None:
    hub = _hub(tmp_path)

    resp = _register(hub, "r1", version)

    assert resp.status_code == 409, resp.text
    body = resp.json()
    assert resp.headers["content-type"] == "application/problem+json"
    assert RunnerVersionProblem.model_validate(body).type == RUNNER_VERSION
    assert body["instance"] == "/api/fleet/runners"
    assert body["status"] == 409
    assert body["reason"] == "too-old"
    assert body["runner_version"] == version
    assert body["hub_version"] == "0.7"
    assert body["floor"] == "0.6"
    assert "upgrade the runner host to 0.6 or later" in body["detail"]


def test_a_runner_newer_than_the_hub_is_refused_too_new(tmp_path: Path) -> None:
    hub = _hub(tmp_path)

    resp = _register(hub, "r1", "0.8.0")

    assert resp.status_code == 409, resp.text
    assert resp.json()["reason"] == "too-new"


@pytest.mark.parametrize("version", ["0.6.0", "0.6.1", "0.7.0"])
def test_a_runner_in_the_window_is_admitted_and_told_the_window(tmp_path: Path, version: str) -> None:
    hub = _hub(tmp_path)

    resp = _register(hub, "r1", version)

    assert resp.status_code == 201, resp.text
    assert resp.json()["hub_version"] == "0.7"
    assert resp.json()["window"] == {"floor": "0.6", "ceiling": "0.7"}


def test_an_unversioned_runner_is_refused(tmp_path: Path) -> None:
    response = _register(_hub(tmp_path), "r1", None)
    assert response.status_code == 409
    assert response.json()["reason"] == "unversioned"


def test_a_refused_registration_leaves_a_never_registered_runner_never_connected(tmp_path: Path) -> None:
    hub = _hub(tmp_path)
    seed_runner(hub, "r1", register=False)

    assert _register(hub, "r1", "0.5.4").status_code == 409

    [runner] = hub.client.get("/api/runners").json()["runners"]
    assert runner["connection"] == "never_connected"
    assert runner["registered_at"] is None
    assert (runner["version"], runner["version_standing"], runner["version_refusal"]) == ("0.5.4", "refused", "too-old")


def test_the_registry_reports_each_runners_version_and_standing(tmp_path: Path) -> None:
    hub = _hub(tmp_path)
    for runner_id in ("r1", "r2", "r3", "r4"):
        seed_runner(hub, runner_id, register=False)
    seed_runner(hub, "r5", register=False)

    _register(hub, "r1", "0.5.4")
    _register(hub, "r2", "0.8.0")
    _register(hub, "r3", "0.6.1")
    _register(hub, "r4", None)

    assert _standings(hub) == {
        "r1": ("0.5.4", "refused", "too-old"),
        "r2": ("0.8.0", "refused", "too-new"),
        "r3": ("0.6.1", "in_window", None),
        "r4": (None, "refused", "unversioned"),
        "r5": (None, None, None),
    }


def test_a_refused_runner_claims_nothing_until_a_later_registration_is_admitted(tmp_path: Path) -> None:
    hub = _hub(tmp_path)
    assert _register(hub, "r1", "0.6.1").status_code == 201
    chunk = hub.client.post("/api/chunks", json={"tokens": ["default:1"]}).json()["chunk_id"]
    assert hub.client.post(f"/api/chunks/{chunk}/promote").status_code == 202
    claim = {"chunk_id": chunk, "runner_id": "r1", "workspace_id": "w1", "environment_ids": ["env-a"]}

    assert _register(hub, "r1", "0.5.4").status_code == 409
    denied = hub.client.post("/api/fleet/routes", json=claim)

    assert denied.status_code == 403, denied.text
    assert denied.json()["status"] == 403
    assert "too-old" in denied.json()["detail"]

    assert _register(hub, "r1", "0.7.0").status_code == 201
    assert hub.client.post("/api/fleet/routes", json=claim).status_code == 201
    assert _standings(hub)["r1"] == ("0.7.0", "in_window", None)
