"""Route-token authorization at the wired hub.

Completions, decisions, and buffered facts are rejected under ``route_token_mode=enforce`` on a mismatched
token or from a runner other than the route's; a body ``runner_id`` is never the caller; release invalidates
the old token, re-key rotates it, ``usage.recorded`` stays ungated, ``warn`` only logs.
"""

from __future__ import annotations

from pathlib import Path

import httpx2
import pytest

from tests.support.scaffolding import HubHarness, build_hub, pointer_token, report_lease, runner_token
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.hub.domain.execution.auth.route import ROUTE_TOKEN_ENFORCE
from winter_fleet.hub.domain.execution.claim import ClaimService, RekeyDeniedNotHolder, RekeyDeniedTerminal

_POINTER = {"source": "default", "ref": "84"}

# build (worker) -> deliver (hub) — the minimum shape a completion/decision/fact needs
# to reach every check under test.
_GRAPH_YAML = """
name: default-delivery
entry: build
nodes:
  build:
    executor: runner
    prompt: |
      Build the change.
    judgement:
      prompt: |
        Assess the build.
      choices:
        pass:
          description: Complete and green.
          to: deliver
        fail:
          description: Incomplete.
          to: build
  deliver:
    executor: hub
    action: pass
    judgement:
      choices:
        success:
          description: Delivered.
          to: done
        failure:
          description: Failed to deliver.
          to: build
"""


def _ingest(hub: HubHarness) -> tuple[str, str]:
    """Mint the graph, ingest+promote a chunk; return (chunk_id, build node_id)."""
    graph = hub.client.post("/api/graphs", json={"definition_yaml": _GRAPH_YAML})
    assert graph.status_code == 201, graph.text
    build_node_id = next(n["node_id"] for n in graph.json()["nodes"] if n["name"] == "build")
    chunk_id = hub.client.post("/api/chunks", json={"tokens": [pointer_token(_POINTER)]}).json()["chunk_id"]
    assert hub.client.post(f"/api/chunks/{chunk_id}/promote").status_code == 202
    return chunk_id, build_node_id


def _claim(hub: HubHarness, chunk_id: str, *, runner_id: str = "r1", headers: dict[str, str] | None = None) -> str:
    """Claim ``chunk_id`` for ``runner_id``; return the plaintext route token."""
    resp = hub.client.post(
        "/api/fleet/routes",
        json={"chunk_id": chunk_id, "runner_id": runner_id, "workspace_id": "w1", "environment_ids": ["e"]},
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    return str(resp.json()["route_token"])


def _completion(node_id: str, *, epoch: int, runner_id: str = "r1", route_token: str | None) -> dict[str, object]:
    body: dict[str, object] = {
        "choice": "pass",
        "epoch": epoch,
        "runner_id": runner_id,
        "from_node_id": node_id,
        "artifacts": [],
    }
    if route_token is not None:
        body["route_token"] = route_token
    return body


def _submit(
    hub: HubHarness, chunk_id: str, *, node_id: str, epoch: int, runner_id: str = "r1", route_token: str | None
) -> httpx2.Response:
    return hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/completions",
        json=_completion(node_id, epoch=epoch, runner_id=runner_id, route_token=route_token),
    )


# Completion apply — token match/mismatch, runner mismatch (AC 2, 4)


def test_completion_with_the_claims_own_token_is_accepted_under_enforce(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, route_token_mode=ROUTE_TOKEN_ENFORCE)
    chunk_id, node_id = _ingest(hub)
    token = _claim(hub, chunk_id)
    report_lease(hub, chunk_id, epoch=1, seq=1, route_token=token)

    resp = _submit(hub, chunk_id, node_id=node_id, epoch=1, route_token=token)

    assert resp.status_code == 200, resp.text
    assert resp.json()["outcome"] != "failure"


def test_completion_with_a_missing_token_is_rejected_under_enforce(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, route_token_mode=ROUTE_TOKEN_ENFORCE)
    chunk_id, node_id = _ingest(hub)
    token = _claim(hub, chunk_id)
    report_lease(hub, chunk_id, epoch=1, seq=1, route_token=token)

    resp = _submit(hub, chunk_id, node_id=node_id, epoch=1, route_token=None)

    assert resp.status_code == 200, resp.text  # ApplyResponse — a semantic failure, not an HTTP error
    assert resp.json()["outcome"] == "failure"


def test_completion_with_a_wrong_token_is_rejected_under_enforce(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, route_token_mode=ROUTE_TOKEN_ENFORCE)
    chunk_id, node_id = _ingest(hub)
    _claim(hub, chunk_id)
    report_lease(hub, chunk_id, epoch=1, seq=1, route_token="not-the-real-token")

    resp = _submit(hub, chunk_id, node_id=node_id, epoch=1, route_token="not-the-real-token")

    assert resp.json()["outcome"] == "failure"


def test_completion_from_a_runner_not_holding_the_route_is_rejected_under_enforce(tmp_path: Path) -> None:
    """The route token is right, but another runner's bearer token presents it."""
    hub = build_hub(tmp_path, route_token_mode=ROUTE_TOKEN_ENFORCE)
    chunk_id, node_id = _ingest(hub)
    token = _claim(hub, chunk_id, runner_id="r1")
    report_lease(hub, chunk_id, epoch=1, seq=1, runner_id="r1", route_token=token)

    resp = _submit(hub, chunk_id, node_id=node_id, epoch=1, runner_id="r2", route_token=token)

    assert resp.json()["outcome"] == "failure"


def test_completion_whose_body_names_another_runner_applies_as_the_tokens_runner_under_enforce(
    tmp_path: Path,
) -> None:
    """The bearer token alone names the caller: a body ``runner_id`` naming any other runner is
    ignored, never a refusal."""
    hub = build_hub(tmp_path, route_token_mode=ROUTE_TOKEN_ENFORCE)
    chunk_id, node_id = _ingest(hub)
    token = _claim(hub, chunk_id, runner_id="r1")
    report_lease(hub, chunk_id, epoch=1, seq=1, runner_id="r1", route_token=token)

    resp = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/completions",
        json=_completion(node_id, epoch=1, runner_id="runner-local", route_token=token),
        headers={"Authorization": f"Bearer {runner_token('r1')}"},
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["outcome"] != "failure"


def test_completion_without_a_token_proceeds_under_warn(tmp_path: Path) -> None:
    """``warn`` is the default: no token at all still applies (no regression from #84a)."""
    hub = build_hub(tmp_path)
    chunk_id, node_id = _ingest(hub)
    _claim(hub, chunk_id)
    report_lease(hub, chunk_id, epoch=1, seq=1)

    resp = _submit(hub, chunk_id, node_id=node_id, epoch=1, route_token=None)

    assert resp.json()["outcome"] != "failure"


# Fact intake — a fabricated lease.minted cannot advance latest_epoch (AC 3)


def test_fabricated_lease_minted_is_rejected_and_cannot_advance_the_fence(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, route_token_mode=ROUTE_TOKEN_ENFORCE)
    chunk_id, _node_id = _ingest(hub)
    token = _claim(hub, chunk_id)
    genuine = report_lease(hub, chunk_id, epoch=1, seq=1, route_token=token)
    assert genuine["applied"] == [1]

    fabricated = report_lease(hub, chunk_id, epoch=99, seq=2, route_token="stolen-guess")

    assert fabricated["rejected"] == [2]
    assert hub.client.get(f"/api/chunks/{chunk_id}").json()["latest_epoch"] == 1


def test_escalation_from_a_non_holder_is_rejected_under_enforce(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, route_token_mode=ROUTE_TOKEN_ENFORCE)
    chunk_id, _node_id = _ingest(hub)
    _claim(hub, chunk_id)

    resp = hub.client.post(
        "/api/fleet/events",
        json={
            "runner_id": "r1",
            "facts": [
                {
                    "seq": 1,
                    "kind": "escalation.recorded",
                    "payload": {"chunk_id": chunk_id, "epoch": 1, "takeover_command": "cd x && resume"},
                }
            ],
        },
    )

    assert resp.json()["rejected"] == [1]
    assert hub.client.get(f"/api/chunks/{chunk_id}").json()["status"] != "needs_human"


# usage.recorded stays ungated — a deliberate exclusion


def test_usage_recorded_applies_without_a_token_even_under_enforce(tmp_path: Path) -> None:
    """The regression guard for the deliberate exclusion (src/winter_fleet/hub/domain/execution/facts.py's own no-fence
    rationale, epic #57/#60 cost attribution): unlike lease/escalation/question, a
    usage row from a caller presenting no token at all is still applied."""
    hub = build_hub(tmp_path, route_token_mode=ROUTE_TOKEN_ENFORCE)
    chunk_id, node_id = _ingest(hub)
    _claim(hub, chunk_id)

    resp = hub.client.post(
        "/api/fleet/events",
        json={
            "runner_id": "r1",
            "facts": [
                {
                    "seq": 1,
                    "kind": "usage.recorded",
                    "payload": {
                        "chunk_id": chunk_id,
                        "node_id": node_id,
                        "epoch": 1,
                        "kind": "worker",
                        "model": "claude-opus-4-8",
                        "input_tokens": 10,
                        "output_tokens": 5,
                        "cache_read_tokens": 0,
                        "cache_create_tokens": 0,
                    },
                }
            ],
        },
    )

    assert resp.json()["applied"] == [1]


def test_lease_minted_for_a_chunk_whose_route_was_released_is_rejected_as_route_ended(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, route_token_mode=ROUTE_TOKEN_ENFORCE)
    chunk_id, _node_id = _ingest(hub)
    token = _claim(hub, chunk_id)
    report_lease(hub, chunk_id, epoch=1, seq=1, route_token=token)
    assert hub.client.post(f"/api/chunks/{chunk_id}/detach").status_code == 202

    ack = report_lease(hub, chunk_id, epoch=1, seq=2, route_token=token)

    assert ack["rejected"] == [2]
    assert ack["route_ended"] == [2]


def test_a_rejection_on_a_chunk_with_a_live_route_is_not_route_ended(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, route_token_mode=ROUTE_TOKEN_ENFORCE)
    chunk_id, _node_id = _ingest(hub)
    _claim(hub, chunk_id)

    ack = report_lease(hub, chunk_id, epoch=1, seq=1, route_token="stolen-guess")

    assert ack["rejected"] == [1]
    assert ack["route_ended"] == []


# route.released invalidates the token; a fresh claim's token is accepted (AC 5)


def test_release_invalidates_the_old_token_and_the_next_claims_token_is_accepted(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, route_token_mode=ROUTE_TOKEN_ENFORCE)
    chunk_id, node_id = _ingest(hub)
    old_token = _claim(hub, chunk_id)
    report_lease(hub, chunk_id, epoch=1, seq=1, route_token=old_token)

    assert hub.client.post(f"/api/chunks/{chunk_id}/detach").status_code == 202

    stale = _submit(hub, chunk_id, node_id=node_id, epoch=1, route_token=old_token)
    assert stale.json()["outcome"] == "failure"

    new_token = _claim(hub, chunk_id)
    assert new_token != old_token
    # The fresh claim reserved epoch 2, above the detached attempt's epoch 1.
    report_lease(hub, chunk_id, epoch=2, seq=2, route_token=new_token)

    fresh = _submit(hub, chunk_id, node_id=node_id, epoch=2, route_token=new_token)
    assert fresh.json()["outcome"] != "failure"


# Re-key — rotates the token; the old plaintext is rejected afterward (AC 6)


def test_rekeyed_unleased_claim_accepts_its_first_completion(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, route_token_mode=ROUTE_TOKEN_ENFORCE)
    chunk_id, node_id = _ingest(hub)
    _claim(hub, chunk_id)  # the claim committed, but its response never reached the runner

    rekeyed = hub.client.post(f"/api/fleet/chunks/{chunk_id}/route-token")
    assert rekeyed.status_code == 200, rekeyed.text
    token = rekeyed.json()["route_token"]
    report_lease(hub, chunk_id, epoch=1, seq=1, route_token=token)

    accepted = _submit(hub, chunk_id, node_id=node_id, epoch=1, route_token=token)
    assert accepted.json()["outcome"] != "failure", accepted.text


def test_rekey_rotates_the_token_and_the_old_one_is_rejected_afterward(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, route_token_mode=ROUTE_TOKEN_ENFORCE)
    chunk_id, node_id = _ingest(hub)
    old_token = _claim(hub, chunk_id)
    report_lease(hub, chunk_id, epoch=1, seq=1, route_token=old_token)

    rekeyed = hub.client.post(f"/api/fleet/chunks/{chunk_id}/route-token")
    assert rekeyed.status_code == 200, rekeyed.text
    new_token = rekeyed.json()["route_token"]
    assert new_token != old_token
    assert rekeyed.json()["chunk_id"] == chunk_id

    stale = _submit(hub, chunk_id, node_id=node_id, epoch=1, route_token=old_token)
    assert stale.json()["outcome"] == "failure"

    fresh = _submit(hub, chunk_id, node_id=node_id, epoch=1, route_token=new_token)
    assert fresh.json()["outcome"] != "failure"


def test_recovery_rekey_refuses_a_replacement_route_even_for_same_runner(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, route_token_mode=ROUTE_TOKEN_ENFORCE)
    chunk_id, node_id = _ingest(hub)
    token = _claim(hub, chunk_id)
    old_route_id = hub.client.get("/api/fleet/chunk-statuses", params={"chunk_id": [chunk_id]}).json()[0]["route_id"]
    report_lease(hub, chunk_id, epoch=1, seq=1, route_token=token)
    released = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/release",
        json={"epoch": 1, "route_token": token, "reason": "retry"},
    )
    assert released.status_code == 200, released.text
    replacement_token = _claim(hub, chunk_id)
    denied = hub.client.post(f"/api/fleet/chunks/{chunk_id}/route-token/recovery", params={"route_id": old_route_id})
    assert denied.status_code == 403, denied.text
    report_lease(hub, chunk_id, epoch=2, seq=2, route_token=replacement_token)
    assert (
        _submit(hub, chunk_id, node_id=node_id, epoch=2, route_token=replacement_token).json()["outcome"] != "failure"
    )


def test_rekey_on_a_chunk_with_no_live_route_is_404(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, _node_id = _ingest(hub)  # ready, never claimed — no live route

    resp = hub.client.post(f"/api/fleet/chunks/{chunk_id}/route-token")

    assert resp.status_code == 404
    assert resp.headers["content-type"] == "application/problem+json"
    assert resp.json()["type"] == "urn:blizzard:problem:route-not-found"
    assert resp.json()["detail"] == f"chunk {chunk_id} has no live route"
    assert resp.json()["instance"] == f"/api/fleet/chunks/{chunk_id}/route-token"


def test_rekey_is_confined_to_the_live_routes_own_runner(tmp_path: Path) -> None:
    """``assert_owns`` against the live route's runner — a different runner's own valid
    bearer token cannot re-key someone else's route."""
    seed_hub = build_hub(tmp_path)
    for runner_id in ("r1", "r2"):
        assert (
            seed_hub.client.post(
                "/api/fleet/runners",
                json={
                    "runner_id": runner_id,
                    "workspace_id": "w1",
                    "capabilities": [{"harness_id": "claude", "default": True}],
                },
            ).status_code
            == 201
        )
    token_r1 = seed_hub.client.post("/api/runners/r1/enrollments").json()["token"]
    token_r2 = seed_hub.client.post("/api/runners/r2/enrollments").json()["token"]

    hub = build_hub(tmp_path)
    chunk_id, _node_id = _ingest(hub)
    _claim(hub, chunk_id, runner_id="r1", headers={"Authorization": f"Bearer {token_r1}"})

    denied = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/route-token", headers={"Authorization": f"Bearer {token_r2}"}
    )
    assert denied.status_code == 403
    assert denied.headers["content-type"] == "application/problem+json"
    assert denied.json()["type"] == "urn:blizzard:problem:route-not-held"
    assert denied.json()["detail"] == "token belongs to runner 'r2', not 'r1'"

    route_id = hub.client.get(
        "/api/fleet/chunk-statuses",
        params={"chunk_id": [chunk_id]},
        headers={"Authorization": f"Bearer {token_r1}"},
    ).json()[0]["route_id"]
    denied_recovery = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/route-token/recovery",
        params={"route_id": route_id},
        headers={"Authorization": f"Bearer {token_r2}"},
    )
    assert denied_recovery.status_code == 403

    allowed = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/route-token", headers={"Authorization": f"Bearer {token_r1}"}
    )
    assert allowed.status_code == 200, allowed.text


@pytest.mark.parametrize("holder", [None, "r2", "r1"])
def test_rekey_lost_route_race_returns_typed_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, holder: str | None
) -> None:
    hub = build_hub(tmp_path)
    chunk_id, _ = _ingest(hub)
    _claim(hub, chunk_id)

    def refuse(*args: object, runner_id: str) -> str:
        raise RekeyDeniedNotHolder(chunk_id=chunk_id, holder=holder)

    monkeypatch.setattr(hub.default_adapter(ClaimService), "rekey", refuse)
    path = f"/api/fleet/chunks/{chunk_id}/route-token"
    response = hub.client.post(path)
    expected_detail = (
        f"chunk {chunk_id} has no live route"
        if holder is None
        else "token belongs to runner 'r1', not 'r2'"
        if holder == "r2"
        else f"chunk {chunk_id} is held by another runner"
    )
    assert response.status_code == (404 if holder is None else 403)
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["type"] == f"urn:blizzard:problem:route-{'not-found' if holder is None else 'not-held'}"
    assert response.json()["detail"] == expected_detail
    assert response.json()["instance"] == path


def test_rekey_terminal_refusal_is_typed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = build_hub(tmp_path)
    chunk_id, _ = _ingest(hub)
    _claim(hub, chunk_id)

    def refuse(*args: object, runner_id: str) -> str:
        raise RekeyDeniedTerminal(chunk_id=chunk_id, status=ChunkStatus.DONE)

    monkeypatch.setattr(hub.default_adapter(ClaimService), "rekey", refuse)
    path = f"/api/fleet/chunks/{chunk_id}/route-token"
    response = hub.client.post(path)
    assert response.status_code == 409
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["type"] == "urn:blizzard:problem:route-terminal"
    assert response.json()["detail"] == f"chunk {chunk_id} is done, its route confers no tenure"
    assert response.json()["instance"] == path


# A runner-config gate decision is gated the same way as a completion


def test_decision_submission_with_a_wrong_token_is_rejected_under_enforce(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, route_token_mode=ROUTE_TOKEN_ENFORCE)
    chunk_id, node_id = _ingest(hub)
    _claim(hub, chunk_id)

    resp = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/decisions",
        json={
            "from_node_id": node_id,
            "epoch": 1,
            "runner_id": "r1",
            "artifacts": [],
            "route_token": "not-the-real-token",
        },
    )

    assert resp.json()["outcome"] == "failure"


def test_decision_submission_with_the_right_token_is_accepted_under_enforce(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, route_token_mode=ROUTE_TOKEN_ENFORCE)
    chunk_id, node_id = _ingest(hub)
    token = _claim(hub, chunk_id)

    resp = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/decisions",
        json={"from_node_id": node_id, "epoch": 1, "runner_id": "r1", "artifacts": [], "route_token": token},
    )

    assert resp.json()["outcome"] == "parked_at_gate", resp.text


def test_malformed_facts_do_not_block_the_stream(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    facts: list[dict[str, object]] = [
        {"seq": 1, "kind": "runner.locally_paused", "payload": {"future": True, "at": "0001-01-01T00:00:00+02:00"}},
        {"seq": 2, "kind": "usage.recorded", "payload": {}},
        {"seq": 3, "kind": "lease.minted", "payload": {"chunk_id": "c", "epoch": []}},
        {"seq": 4, "kind": "future.kind", "payload": {"unknown": 1}},
        {"seq": 5, "kind": "runner.locally_resumed", "payload": None},
        {"seq": 6, "kind": "runner.locally_resumed", "payload": {}},
        {"seq": 7, "kind": "event.recorded", "payload": {"kind": "command-failed"}},
    ]
    body = {"runner_id": "r1", "facts": facts}
    response = hub.client.post("/api/fleet/events", json=body)
    assert response.status_code == 200, response.text
    ack = response.json()
    assert ack["applied"] == [1, 6]
    assert ack["rejected"] == [2, 3, 4, 5, 7]
    assert ack["route_ended"] == []
    assert ack["high_water"] == 6
    replay = hub.client.post("/api/fleet/events", json=body).json()
    assert replay["already_applied"] == [1, 2, 3, 4, 5, 6]
    assert replay["rejected"] == [7]
