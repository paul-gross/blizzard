"""``GET /api/runners/{runner_id}/next-claim`` — one runner's next claim, explained (component tier).

The route applies no claim bar: a paused or retired runner is answered like any other. Only an unknown id is refused."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.support.hub_request_auth import bearer, enroll_runner
from tests.support.scaffolding import HubHarness, build_hub

_CAPABILITIES = [{"harness_id": "claude", "default": True}]


def _register(hub: HubHarness, runner_id: str = "r1") -> None:
    resp = hub.client.post(
        "/api/fleet/runners", json={"runner_id": runner_id, "workspace_id": "w1", "capabilities": _CAPABILITIES}
    )
    assert resp.status_code == 201, resp.text


def _ready(hub: HubHarness, ref: str) -> str:
    resp = hub.client.post("/api/chunks", json={"tokens": [f"default:{ref}"]})
    assert resp.status_code == 201, resp.text
    chunk_id = str(resp.json()["chunk_id"])
    assert hub.client.post(f"/api/chunks/{chunk_id}/promote").status_code == 202
    return chunk_id


def _blocked_queue(hub: HubHarness) -> tuple[str, str]:
    dependent, prerequisite = _ready(hub, "1"), _ready(hub, "2")
    declared = hub.client.post(f"/api/chunks/{dependent}/dependencies", json={"prerequisite_chunk_id": prerequisite})
    assert declared.status_code == 202, declared.text
    return dependent, prerequisite


@pytest.mark.parametrize("lifecycle", ["pause", "retire"])
def test_a_paused_or_retired_runner_still_has_its_next_claim_explained(tmp_path: Path, lifecycle: str) -> None:
    hub = build_hub(tmp_path)
    _register(hub)
    dependent, prerequisite = _blocked_queue(hub)
    before = hub.client.get("/api/runners/r1/next-claim")
    assert before.status_code == 200, before.text
    assert hub.client.post(f"/api/runners/r1/{lifecycle}", json={"by": "op"}).status_code == 200

    resp = hub.client.get("/api/runners/r1/next-claim")
    assert resp.status_code == 200, resp.text
    assert resp.json() == before.json()
    body = resp.json()
    assert body["next"]["chunk_id"] == prerequisite
    assert [(e["chunk_id"], e["reason"], e["prerequisite"], e["prerequisite_count"]) for e in body["passed"]] == [
        (dependent, "blocked", prerequisite, 1)
    ]
    assert body["passed_total"] == 1
    assert body["if_holding"] is None
    assert [e["chunk_id"] for e in body["held_at"]] == [dependent]
    alternative = body["without_repository_targets"]
    assert {k: v for k, v in alternative.items() if k != "excluded"} == {
        k: v for k, v in body.items() if k != "without_repository_targets"
    }, "with no link naming its own branch, both scenarios walk alike"
    assert alternative["excluded"] == 0


def test_an_unknown_runner_is_404(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    resp = hub.client.get("/api/runners/does-not-exist/next-claim")
    assert resp.status_code == 404
    assert resp.json()["type"] == "urn:blizzard:problem:runner-not-found"


def test_workspace_limit_excludes_head_in_both_explanation_scenarios(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _register(hub)
    host = hub.client.post("/api/hosts", json={"name": "limited"}).json()
    assert hub.client.post(f"/api/hosts/{host['host_id']}/adoptions", json={"runner_ids": ["r1"]}).status_code == 200
    assert (
        hub.client.post(
            "/api/fleet/host",
            json={"name": "limited", "workspaces": [{"workspace_id": "w1", "claim_limit": 1}]},
            headers=bearer(host["token"]),
        ).status_code
        == 200
    )
    head = _ready(hub, "1")
    assert hub.client.patch(f"/api/chunks/{head}", json={"environments_wanted": 2}).status_code == 202
    follower = _ready(hub, "2")
    token = enroll_runner(hub, "r1")
    response = hub.client.get("/api/runners/r1/next-claim")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["without_repository_targets"]["excluded"] == 1
    for scenario in (body, body["without_repository_targets"]):
        for policy, field in (("pass-over", "next"), ("hold", "if_holding")):
            peek = hub.client.post(
                "/api/fleet/queue/peek",
                json={"capabilities": _CAPABILITIES, "policy": policy, "projects": ["default"]},
                headers=bearer(token),
            )
            assert peek.status_code == 200, peek.text
            assert scenario[field]["chunk_id"] == peek.json()["entries"][0]["chunk_id"] == follower
