"""``POST /api/fleet/chunks/{chunk_id}/release`` at the wired hub (component tier) — each answer the
route gives, the chunk re-deriving ``ready`` at its node after an accepted release, and the feed's
``released`` entry naming the holder and the reason."""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import httpx2
import pytest

from tests.support.runner_fakes import FakeHarness, FakeHub, FakeProbe, FakeProvider, make_context, make_store
from tests.support.scaffolding import HubHarness, build_hub, emitted_events, pointer_token, report_escalation
from tests.support.takeover_unit import record_requeue_in_unit
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.hub_event_types import HubEventType
from winter_fleet.hub.domain.execution.auth.route import ROUTE_TOKEN_ENFORCE
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.hub.client import HubClientError
from winter_fleet.runner.hub.internal.http_hub import chunk_state
from winter_fleet.runner.hub.node_steps import envelope_of
from winter_fleet.runner.loop.steps import BindingRecovery, Fill
from winter_fleet.runner.node_steps.chunk_state import ChunkState
from winter_fleet.runner.node_steps.envelope import Envelope
from winter_fleet.wire.chunk import CHUNK_NOT_FOUND, ChunkStatusView
from winter_fleet.wire.envelope import NodeEnvelope
from winter_fleet.wire.release import RELEASE_REFUSAL, ReleaseProblem
from winter_fleet.wire.route import ROUTE_NOT_HELD, RouteNotHeldProblem

_GRAPH_YAML = """
name: two-step
entry: plan
nodes:
  plan:
    executor: runner
    prompt: |
      Plan the change.
    judgement:
      prompt: |
        Assess the plan.
      choices:
        pass:
          description: Planned.
          to: build
  build:
    executor: runner
    prompt: |
      Build the change.
    judgement:
      prompt: |
        Assess the build.
      choices:
        pass:
          description: Built.
          to: done
"""


def _claimed(hub: HubHarness) -> tuple[str, str]:
    """Ingest, promote, and claim a chunk for ``r1``; return (chunk_id, route token)."""
    assert hub.client.post("/api/graphs", json={"definition_yaml": _GRAPH_YAML}).status_code == 201
    chunk_id = hub.client.post(
        "/api/chunks", json={"tokens": [pointer_token({"source": "default", "ref": "9"})]}
    ).json()["chunk_id"]
    assert hub.client.post(f"/api/chunks/{chunk_id}/promote").status_code == 202
    claim = hub.client.post(
        "/api/fleet/routes",
        json={"chunk_id": chunk_id, "runner_id": "r1", "workspace_id": "w1", "environment_ids": ["e"]},
    )
    assert claim.status_code == 201, claim.text
    return chunk_id, str(claim.json()["route_token"])


def _release(
    hub: HubHarness,
    chunk_id: str,
    *,
    epoch: int = 1,
    route_token: str | None,
    runner_id: str = "r1",
    reason: str = "throttled",
) -> httpx2.Response:
    # The harness authenticates as the body's `runner_id`; the hub itself never reads it.
    body: dict[str, object] = {"epoch": epoch, "reason": reason, "runner_id": runner_id}
    if route_token is not None:
        body["route_token"] = route_token
    return hub.client.post(f"/api/fleet/chunks/{chunk_id}/release", json=body)


def _status(hub: HubHarness, chunk_id: str) -> str:
    return str(hub.client.get(f"/api/chunks/{chunk_id}").json()["status"])


def test_throttled_release_fences_replacement_and_preserves_ordinary_admission(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, token = _claimed(hub)
    status = hub.client.get("/api/fleet/chunk-statuses", params={"chunk_id": [chunk_id]}).json()[0]
    old_route = status["route_id"]
    assert _release(hub, chunk_id, route_token=token).status_code == 200
    claim = hub.client.post(
        "/api/fleet/routes",
        json={"chunk_id": chunk_id, "runner_id": "r1", "workspace_id": "w1", "environment_ids": ["e"]},
    )
    assert claim.status_code == 201, claim.text
    status = hub.client.get("/api/fleet/chunk-statuses", params={"chunk_id": [chunk_id]}).json()[0]
    path = f"/api/fleet/chunks/{chunk_id}/release-throttled"
    body = {
        "runner_id": "r1",
        "epoch": status["latest_epoch"],
        "route_id": old_route,
        "route_token": claim.json()["route_token"],
    }
    assert hub.client.post(path, json=body).status_code == 409
    assert _status(hub, chunk_id) == "running"
    body["route_id"] = status["route_id"]
    assert hub.client.post(path, json={**body, "route_token": "bad"}).status_code == 403
    assert hub.client.post(path, json={**body, "runner_id": "r2"}).status_code == 403
    assert hub.client.post(path, json={**body, "epoch": 0}).status_code == 409
    response = hub.client.post(path, json=body)
    assert response.status_code == 200, response.text
    entry = next(
        row
        for row in hub.client.get("/api/activity").json()["activity"]
        if row["key"] == f"route_released:{response.json()['released_id']}"
    )
    assert entry["reason"] == "throttled"
    assert _status(hub, chunk_id) == "ready"


def test_throttled_release_does_not_bypass_ordinary_human_hold(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, token = _claimed(hub)
    assert report_escalation(hub, chunk_id, epoch=1, seq=1)["applied"] == [1]
    status = hub.client.get("/api/fleet/chunk-statuses", params={"chunk_id": [chunk_id]}).json()[0]
    response = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/release-throttled",
        json={"runner_id": "r1", "epoch": 1, "route_id": status["route_id"], "route_token": token},
    )
    assert response.status_code == 409
    assert _status(hub, chunk_id) == "needs_human"


def test_active_dormant_wire_releases_only_observed_holder(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, route_token_mode=ROUTE_TOKEN_ENFORCE)
    chunk_id, token = _claimed(hub)
    status = hub.client.get("/api/fleet/chunk-statuses", params={"chunk_id": [chunk_id]}).json()[0]
    path = f"/api/fleet/chunks/{chunk_id}/release-incomplete-binding"
    body = {
        "kind": "active-dormant",
        "runner_id": "r1",
        "epoch": 1,
        "route_id": status["route_id"],
        "workspace_id": "w1",
        "environment_ids": ["e"],
    }
    assert hub.client.post(path, json={**body, "runner_id": "r2"}).status_code == 403
    assert hub.client.post(path, json={**body, "route_id": "old"}).status_code == 409
    assert _release(hub, chunk_id, route_token="bad").status_code == 403
    assert hub.client.post(path, json=body).status_code == 200
    assert _status(hub, chunk_id) == "ready"
    assert token
    operation = hub.client.get("/openapi.json").json()["paths"][
        "/api/fleet/chunks/{chunk_id}/release-incomplete-binding"
    ]["post"]
    variants = operation["requestBody"]["content"]["application/json"]["schema"]["anyOf"]
    assert {v["$ref"].split("/")[-1] for v in variants} == {
        "IncompleteBindingReleaseRequest",
        "ActiveDormantReleaseRequest",
    }


@pytest.mark.parametrize("kind", ["active-dormant", "incomplete-binding"])
def test_recovery_pause_precedes_stale_observation_and_token_precedes_policy(tmp_path: Path, kind: str) -> None:
    hub = build_hub(tmp_path, route_token_mode=ROUTE_TOKEN_ENFORCE)
    chunk_id, token = _claimed(hub)
    assert hub.client.post(f"/api/chunks/{chunk_id}/pause", json={}).status_code == 202
    body = {
        "kind": kind,
        "runner_id": "r1",
        "epoch": 0,
        "route_id": "old",
        "workspace_id": "w1",
        "environment_ids": ["e"],
        "route_token": token,
        "local_environment_ids": [],
        "local_workspace_ids": [],
    }
    path = f"/api/fleet/chunks/{chunk_id}/release-incomplete-binding"
    response = hub.client.post(path, json=body)
    assert response.status_code == 409, response.text
    assert response.json()["type"] == RELEASE_REFUSAL
    assert response.json()["reason"] == "not-running"
    if kind == "incomplete-binding":
        assert hub.client.post(path, json={**body, "route_token": "bad"}).status_code == 403
    assert _status(hub, chunk_id) == "paused"


@pytest.mark.parametrize("refusal", ["none", "ordinary", "token", "route", "occupancy", "complete", "epoch"])
def test_incomplete_recovery_fences_escalated_route_and_preserves_escalation(tmp_path: Path, refusal: str) -> None:
    hub = build_hub(tmp_path)
    chunk_id, token = _claimed(hub)
    assert report_escalation(hub, chunk_id, epoch=1, seq=1)["applied"] == [1]
    assert _status(hub, chunk_id) == "needs_human"
    status = hub.client.get("/api/fleet/chunk-statuses", params={"chunk_id": [chunk_id]}).json()[0]
    body: dict[str, object] = {
        "epoch": 1,
        "route_token": token,
        "runner_id": "r1",
        "route_id": status["route_id"],
        "workspace_id": "w1",
        "environment_ids": ["e"],
        "local_environment_ids": [],
        "local_workspace_ids": [],
    }
    if refusal == "ordinary":
        response = _release(hub, chunk_id, route_token=token)
    else:
        if refusal == "token":
            body["route_token"] = "incorrect"
        elif refusal == "route":
            body["route_id"] = "stale-route"
        elif refusal == "occupancy":
            body["environment_ids"] = ["old"]
        elif refusal == "complete":
            body["local_environment_ids"] = ["e"]
            body["local_workspace_ids"] = ["w1"]
        elif refusal == "epoch":
            body["epoch"] = 0
        response = hub.client.post(f"/api/fleet/chunks/{chunk_id}/release-incomplete-binding", json=body)
    assert response.status_code == (200 if refusal == "none" else (403 if refusal == "token" else 409)), response.text
    assert _status(hub, chunk_id) == "needs_human"
    after = hub.client.get("/api/fleet/chunk-statuses", params={"chunk_id": [chunk_id]}).json()[0]
    assert (after["route_runner_id"] is None) == (refusal == "none")


@pytest.mark.parametrize("lost_ack", [False, True])
def test_requeued_incomplete_route_releases_hub_then_whole_local_set(tmp_path: Path, lost_ack: bool) -> None:
    hub = build_hub(tmp_path)
    chunk_id, _token = _claimed(hub)
    assert report_escalation(hub, chunk_id, epoch=1, seq=1)["applied"] == [1]

    class Hub(FakeHub):
        def get_envelope(self, chunk_id: str) -> Envelope:
            response = hub.client.get(f"/api/fleet/chunks/{chunk_id}/envelope")
            assert response.status_code == 200, response.text
            return envelope_of(NodeEnvelope.model_validate(response.json()))

        def chunk_statuses(self, chunk_ids: Iterable[str]) -> dict[str, ChunkState]:
            response = hub.client.get("/api/fleet/chunk-statuses", params={"chunk_id": list(chunk_ids)})
            return {row["chunk_id"]: chunk_state(ChunkStatusView.model_validate(row)) for row in response.json()}

        def release_incomplete_binding(self, chunk_id: str, **kwargs: Any) -> bool:
            response = hub.client.post(
                f"/api/fleet/chunks/{chunk_id}/release-incomplete-binding", json={**kwargs, "runner_id": "r1"}
            )
            if lost_ack:
                raise HubClientError("response lost")
            return response.status_code == 200

        def rekey_route_token_for_recovery(self, chunk_id: str, *, route_id: str) -> str:
            response = hub.client.post(
                f"/api/fleet/chunks/{chunk_id}/route-token/recovery", params={"route_id": route_id}
            )
            assert response.status_code == 200, response.text
            return str(response.json()["route_token"])

    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    now = hub.clock.now()
    store.record_binding(
        chunk_id=chunk_id, environment_id="local", workdir="/ws/local", bound_at=now, workspace_id="ws1"
    )
    record_requeue_in_unit(store, chunk_id=chunk_id, at=now)
    store.set_route_token(chunk_id, token="stale-token-from-previous-route", at=now)
    harness = FakeHarness(
        handle=WorkerHandle(session_id="s", pid=100, process_start_time="p", pgid=100), verdict="pass"
    )
    ctx = make_context(
        store,
        hub=Hub(),
        provider=FakeProvider({"local": "/ws/local"}),
        harness=harness,
        probe=FakeProbe(),
        clock=FixedClock(now),
    )
    Fill(ctx).run()
    if lost_ack:
        assert store.held_environment_ids() == ["local"]
        BindingRecovery(ctx).run()
    assert store.held_environment_ids() == []
    assert harness.spawns == []
    status = hub.client.get("/api/fleet/chunk-statuses", params={"chunk_id": [chunk_id]}).json()[0]
    assert status["route_runner_id"] is None
    assert status["status"] == "needs_human"


def test_incomplete_recovery_declares_and_returns_problem_refusals(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    path = "/api/fleet/chunks/{chunk_id}/release-incomplete-binding"
    operation = hub.client.get("/openapi.json").json()["paths"][path]["post"]
    assert {"403", "404", "409"} <= set(operation["responses"])
    response = hub.client.post(
        "/api/fleet/chunks/ch_missing/release-incomplete-binding",
        json={
            "runner_id": "r1",
            "epoch": 1,
            "route_token": "token",
            "route_id": "route",
            "workspace_id": "ws",
            "environment_ids": ["a", "b"],
            "local_environment_ids": ["a"],
            "local_workspace_ids": ["ws"],
        },
    )
    assert response.status_code == 404
    assert response.json()["type"] == CHUNK_NOT_FOUND


def test_an_accepted_release_answers_200_and_the_chunk_reads_ready(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, route_token_mode=ROUTE_TOKEN_ENFORCE)
    chunk_id, token = _claimed(hub)

    resp = _release(hub, chunk_id, route_token=token)

    assert resp.status_code == 200, resp.text
    assert resp.json()["chunk_id"] == chunk_id
    assert isinstance(resp.json()["released_id"], int)
    assert _status(hub, chunk_id) == "ready"


def test_a_stale_epoch_is_refused_409_naming_stale(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, route_token_mode=ROUTE_TOKEN_ENFORCE)
    chunk_id, token = _claimed(hub)

    resp = _release(hub, chunk_id, epoch=0, route_token=token)

    assert resp.status_code == 409, resp.text
    assert resp.headers["content-type"] == "application/problem+json"
    body = ReleaseProblem.model_validate(resp.json())
    assert body.type == RELEASE_REFUSAL
    assert "chunk_id" not in resp.json()
    assert body.instance == f"/api/fleet/chunks/{chunk_id}/release"
    assert body.reason == "stale"
    assert body.detail == f"chunk {chunk_id}: release refused: stale"
    assert _status(hub, chunk_id) == "running"


def test_a_caller_not_holding_the_route_is_refused_403(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, token = _claimed(hub)

    resp = _release(hub, chunk_id, route_token=token, runner_id="r2")

    assert resp.status_code == 403, resp.text
    assert resp.headers["content-type"] == "application/problem+json"
    assert RouteNotHeldProblem.model_validate(resp.json()).type == ROUTE_NOT_HELD
    assert _status(hub, chunk_id) == "running"


@pytest.mark.parametrize("reason", ["", "x" * 65])
def test_a_reason_outside_its_bounds_is_refused_422(tmp_path: Path, reason: str) -> None:
    hub = build_hub(tmp_path)
    chunk_id, token = _claimed(hub)

    resp = _release(hub, chunk_id, route_token=token, reason=reason)

    assert resp.status_code == 422, resp.text
    assert resp.headers["content-type"] == "application/json"
    assert _status(hub, chunk_id) == "running"


def test_an_unknown_chunk_is_404(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)

    resp = _release(hub, "ch_nope", route_token=None)
    assert resp.status_code == 404
    assert resp.headers["content-type"] == "application/problem+json"
    assert resp.json()["type"] == CHUNK_NOT_FOUND
    assert resp.json()["detail"] == "unknown chunk ch_nope"


def test_a_mismatched_route_token_is_refused_403_under_enforce(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, route_token_mode=ROUTE_TOKEN_ENFORCE)
    chunk_id, _ = _claimed(hub)

    resp = _release(hub, chunk_id, route_token="not-the-token")

    assert resp.status_code == 403, resp.text
    assert _status(hub, chunk_id) == "running"


def test_a_mismatched_route_token_proceeds_under_warn(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, _ = _claimed(hub)

    resp = _release(hub, chunk_id, route_token="not-the-token")

    assert resp.status_code == 200, resp.text
    assert _status(hub, chunk_id) == "ready"


def test_the_feed_reads_the_release_as_released_by_its_runner_with_its_reason(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, token = _claimed(hub)
    released_id = _release(hub, chunk_id, route_token=token, reason="usage-limited").json()["released_id"]

    rows = hub.client.get("/api/activity").json()["activity"]

    entry = next(row for row in rows if row["key"] == f"route_released:{released_id}")
    assert entry["cause"] == "released"
    assert entry["runner_id"] == "r1"
    assert entry["reason"] == "usage-limited"


def test_the_live_frame_names_the_releasing_runner_and_its_reason(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, token = _claimed(hub)

    released_id = _release(hub, chunk_id, route_token=token).json()["released_id"]

    events = emitted_events(hub)
    frame = [json.loads(e["data"]) for e in events if e["event"] == HubEventType.CHUNK_CHANGED][-1]
    assert frame["cause"] == "released"
    assert frame["status"] == "ready"
    assert frame["runner_id"] == "r1"
    assert frame["reason"] == "throttled"
    assert frame["key"] == f"route_released:{released_id}"
    assert events[-1]["event"] == HubEventType.QUEUE_CHANGED
