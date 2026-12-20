"""Human gates on the wired hub — component tier.

A graph gate opens a decision on arrival and rejects a worker transition out of it; a
runner-config gate submits a decision in place of a transition; resolution is
first-write-wins, and ``requeue`` closes an escalation by supersession.
"""

from __future__ import annotations

import contextlib
import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from tests.support.scaffolding import (
    HubHarness,
    assert_all_timestamps_utc,
    build_hub,
    chunk_rows,
    emitted_events,
    hub_scoped,
    pointer_token,
    report_escalation,
    report_lease,
)
from winter_fleet.hub.domain.chunk.model import ChunkFacts
from winter_fleet.hub.domain.execution import apply
from winter_fleet.hub.domain.graph.model import Graph
from winter_fleet.hub.store import schema as s

_POINTER = {"source": "default", "ref": "7"}

# build (worker) -> approve-gate (human) -> deliver (hub). The gate is the sample-graph
# shape, reduced to the minimum this suite drives.
_GATE_YAML = """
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
          to: approve-gate
        fail:
          description: Incomplete.
          to: build
  approve-gate:
    executor: runner
    judgement:
      by: human
      choices:
        approve:
          description: Ship it — proceed to delivery.
          to: deliver
        reject:
          description: Send it back to build.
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

# A gateless build -> deliver graph, for the runner-config gate (gating a WORKER node).
_PLAIN_YAML = """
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

_BUILD_ARTIFACT = {
    "name": "acme/widget",
    "kind": "git_commit",
    "repo": "acme/widget",
    "branch_name": "b",
    "commit_hash": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
}


def _ingest(hub: HubHarness, yaml_body: str) -> tuple[str, dict[str, Any]]:
    """Mint the graph, ingest a chunk, and return (chunk_id, node-name -> node_id)."""
    graph = hub.client.post("/api/graphs", json={"definition_yaml": yaml_body})
    assert graph.status_code == 201, graph.text
    nodes = {n["name"]: n["node_id"] for n in graph.json()["nodes"]}
    chunk_id = hub.client.post("/api/chunks", json={"tokens": [pointer_token(_POINTER)]}).json()["chunk_id"]
    assert hub.client.post(f"/api/chunks/{chunk_id}/promote").status_code == 202  # ready to claim
    return chunk_id, nodes


def _claim_and_lease(hub: HubHarness, chunk_id: str, *, epoch: int = 1, seq: int = 1) -> None:
    hub.client.post(
        "/api/fleet/routes",
        json={"chunk_id": chunk_id, "runner_id": "r1", "workspace_id": "w1", "environment_ids": ["e"]},
    )
    report_lease(hub, chunk_id, epoch=epoch, seq=seq)


def _completion(
    node_id: str,
    *,
    choice: str,
    epoch: int = 1,
    decision_id: str | None = None,
    artifacts: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "choice": choice,
        "epoch": epoch,
        "runner_id": "r1",
        "from_node_id": node_id,
        "artifacts": artifacts if artifacts is not None else [],
    }
    if decision_id is not None:
        body["decision_id"] = decision_id
    return body


# --------------------------------------------------------------------------- #
# Graph gate


def test_graph_gate_opens_a_decision_and_parks(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, nodes = _ingest(hub, _GATE_YAML)
    _claim_and_lease(hub, chunk_id)

    # build passes -> the transition lands on the human gate: the hub opens a decision.
    resp = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/completions",
        json=_completion(nodes["build"], choice="pass", artifacts=[_BUILD_ARTIFACT]),
    )
    assert resp.json()["outcome"] == "parked_at_gate", resp.text

    detail = hub.client.get(f"/api/chunks/{chunk_id}").json()
    assert detail["status"] == "waiting_on_human"
    decision = detail["decision"]
    assert decision is not None and decision["node_name"] == "approve-gate"
    assert {c["name"] for c in decision["choices"]} == {"approve", "reject"}
    assert decision["imposed_by_runner_id"] is None  # the graph declared this gate

    # The open decision is surfaced fleet-wide.
    resp = hub.client.get("/api/decisions")
    open_list = resp.json()["decisions"]
    assert [d["decision_id"] for d in open_list] == [decision["decision_id"]]
    assert_all_timestamps_utc(resp.json())  # bzh:utc-instants — submitted_at


def test_the_arrival_rolls_back_when_the_gate_open_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = build_hub(tmp_path)
    chunk_id, nodes = _ingest(hub, _GATE_YAML)
    _claim_and_lease(hub, chunk_id)

    def _refuse(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("gate arrival refused")

    monkeypatch.setattr(apply, "open_graph_gate_on_arrival", _refuse)
    with contextlib.suppress(RuntimeError):
        hub.client.post(
            f"/api/fleet/chunks/{chunk_id}/completions",
            json=_completion(nodes["build"], choice="pass", artifacts=[_BUILD_ARTIFACT]),
        )

    detail = hub.client.get(f"/api/chunks/{chunk_id}").json()
    assert detail["current_node_name"] == "build", "the transition rolled back with the failed gate open"


def test_worker_transition_out_of_a_gate_is_rejected(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, nodes = _ingest(hub, _GATE_YAML)
    _claim_and_lease(hub, chunk_id)
    hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/completions",
        json=_completion(nodes["build"], choice="pass", artifacts=[_BUILD_ARTIFACT]),
    )

    # A plain worker transition OUT of the human-judged gate (no decision_id) is rejected.
    resp = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/completions",
        json=_completion(nodes["approve-gate"], choice="approve"),
    )
    assert resp.json()["outcome"] == "failure"
    assert "human signoff required" in resp.json()["detail"]
    # Still parked — nothing advanced.
    assert hub.client.get(f"/api/chunks/{chunk_id}").json()["status"] == "waiting_on_human"


def test_decide_then_resolving_transition_advances_the_chunk(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, nodes = _ingest(hub, _GATE_YAML)
    _claim_and_lease(hub, chunk_id)
    hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/completions",
        json=_completion(nodes["build"], choice="pass", artifacts=[_BUILD_ARTIFACT]),
    )
    decision_id = hub.client.get(f"/api/chunks/{chunk_id}").json()["decision"]["decision_id"]

    # A person decides — first-write-wins.
    resolve = hub.client.post(f"/api/decisions/{decision_id}/resolutions", json={"choice": "approve"})
    assert resolve.status_code == 200, resolve.text
    assert_all_timestamps_utc(resolve.json())  # bzh:utc-instants — resolved_at
    # Resolved: no longer waiting_on_human (route still live -> running), decision resolved.
    mid = hub.client.get(f"/api/chunks/{chunk_id}").json()
    assert mid["status"] == "running"
    assert mid["decision"]["resolved_choice"] == "approve" and mid["decision"]["transitioned"] is False

    # The holding runner records the resolving transition referencing the decision — a
    # moment after the gate's own arrival, so the two same-epoch transitions order by time.
    hub.clock.advance(timedelta(seconds=1))
    resolving = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/completions",
        json=_completion(nodes["approve-gate"], choice="approve", decision_id=decision_id),
    )
    # approve -> deliver (a hub node): its turn's `pass` action answers.
    assert resolving.json()["outcome"] == "hub_node_taken", resolving.text
    hub.settle_turns()
    done_resp = hub.client.get(f"/api/chunks/{chunk_id}")
    done = done_resp.json()
    assert done["status"] == "done"
    assert_all_timestamps_utc(done_resp.json())  # bzh:utc-instants — transitions[].recorded_at
    # The decision is now transitioned; it drops off the chunk's live decision + the open list.
    assert done["decision"] is None
    assert hub.client.get("/api/decisions").json()["decisions"] == []


def test_resolution_is_first_write_wins(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, nodes = _ingest(hub, _GATE_YAML)
    _claim_and_lease(hub, chunk_id)
    hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/completions",
        json=_completion(nodes["build"], choice="pass", artifacts=[_BUILD_ARTIFACT]),
    )
    decision_id = hub.client.get(f"/api/chunks/{chunk_id}").json()["decision"]["decision_id"]

    first = hub.client.post(
        f"/api/decisions/{decision_id}/resolutions", json={"choice": "approve", "resolved_by": "ada"}
    )
    assert first.status_code == 200
    second = hub.client.post(
        f"/api/decisions/{decision_id}/resolutions", json={"choice": "reject", "resolved_by": "bob"}
    )
    assert second.status_code == 409
    # `resolved_by` in the body is a spoof attempt — the route overwrites it with the
    # resolved session identity, `"operator"` under the default `auth.mode = "none"`.
    assert second.json()["already_resolved_by"] == "operator"


def test_decide_unknown_choice_is_400(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, nodes = _ingest(hub, _GATE_YAML)
    _claim_and_lease(hub, chunk_id)
    hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/completions",
        json=_completion(nodes["build"], choice="pass", artifacts=[_BUILD_ARTIFACT]),
    )
    decision_id = hub.client.get(f"/api/chunks/{chunk_id}").json()["decision"]["decision_id"]
    resp = hub.client.post(f"/api/decisions/{decision_id}/resolutions", json={"choice": "maybe"})
    assert resp.status_code == 400


# --------------------------------------------------------------------------- #
# Runner-config gate (a worker node, gated by the runner)


def test_runner_config_gate_submits_a_decision_for_a_worker_node(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, nodes = _ingest(hub, _PLAIN_YAML)
    _claim_and_lease(hub, chunk_id)

    # The runner gates `build` by config: instead of a transition it POSTs a decision,
    # carrying the step's artifacts; the choice set is the node's own (pass/fail).
    resp = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/decisions",
        json={"from_node_id": nodes["build"], "epoch": 1, "runner_id": "r1", "artifacts": [_BUILD_ARTIFACT]},
    )
    assert resp.json()["outcome"] == "parked_at_gate", resp.text

    detail = hub.client.get(f"/api/chunks/{chunk_id}").json()
    assert detail["status"] == "waiting_on_human"
    decision = detail["decision"]
    assert decision["node_name"] == "build"
    assert {c["name"] for c in decision["choices"]} == {"pass", "fail"}
    assert decision["imposed_by_runner_id"] == "r1"  # the submitting runner's configuration imposed it
    assert decision["imposed_by_runner_name"] == "r1"  # the runner's registered name, added under its id
    listed = hub.client.get("/api/decisions").json()["decisions"]
    assert [(d["imposed_by_runner_id"], d["imposed_by_runner_name"]) for d in listed] == [("r1", "r1")]
    # The gated step's artifact committed atomically with the decision.
    assert any(a["name"] == "acme/widget" for a in detail["artifacts"])

    # Resolve pass, then the resolving transition (from the worker node, decision_id set)
    # advances build -> deliver.
    hub.client.post(f"/api/decisions/{decision['decision_id']}/resolutions", json={"choice": "pass"})
    resolving = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/completions",
        json=_completion(nodes["build"], choice="pass", decision_id=decision["decision_id"]),
    )
    assert resolving.json()["outcome"] == "hub_node_taken", resolving.text
    hub.settle_turns()
    assert hub.client.get(f"/api/chunks/{chunk_id}").json()["status"] == "done"


_CHECKED_YAML = _PLAIN_YAML.replace(
    "    prompt: |\n      Build the change.\n",
    "    prompt: |\n      Build the change.\n    checks:\n      - make test\n",
).replace(
    "          to: deliver\n        fail:", "          to: deliver\n          requires_checks: true\n        fail:", 1
)


def _gate_with_checks(hub: HubHarness, passed: bool) -> tuple[str, dict[str, Any], dict[str, Any]]:
    chunk_id, nodes = _ingest(hub, _CHECKED_YAML)
    _claim_and_lease(hub, chunk_id)
    resp = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/decisions",
        json={
            "from_node_id": nodes["build"],
            "epoch": 1,
            "runner_id": "r1",
            "check_results": [{"command": "make test", "passed": passed}],
            "artifacts": [_BUILD_ARTIFACT],
        },
    )
    assert resp.json()["outcome"] == "parked_at_gate", resp.text
    return chunk_id, nodes, hub.client.get(f"/api/chunks/{chunk_id}").json()["decision"]


def test_a_human_resolving_a_requires_checks_choice_over_a_red_check_overrides_it(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, nodes, decision = _gate_with_checks(hub, passed=False)
    assert decision["check_results"] == [{"command": "make test", "passed": False}]
    assert {c["name"]: c["requires_checks"] for c in decision["choices"]} == {"pass": True, "fail": False}

    resolve = hub.client.post(f"/api/decisions/{decision['decision_id']}/resolutions", json={"choice": "pass"})

    assert resolve.status_code == 200, resolve.text
    assert resolve.json()["overrode_red_checks"] is True
    read = hub.client.get(f"/api/chunks/{chunk_id}").json()["decision"]
    assert read["overrode_red_checks"] is True and read["check_results"] == decision["check_results"]
    resolving = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/completions",
        json=_completion(nodes["build"], choice="pass", decision_id=decision["decision_id"]),
    )
    assert resolving.json()["outcome"] == "hub_node_taken", resolving.text


def test_resolving_an_ungated_choice_or_over_green_checks_records_no_override(tmp_path: Path) -> None:
    (tmp_path / "red").mkdir()
    (tmp_path / "green").mkdir()
    red = build_hub(tmp_path / "red")
    _, _, over_red = _gate_with_checks(red, passed=False)
    ungated = red.client.post(f"/api/decisions/{over_red['decision_id']}/resolutions", json={"choice": "fail"})
    assert ungated.json()["overrode_red_checks"] is False

    green = build_hub(tmp_path / "green")
    _, _, over_green = _gate_with_checks(green, passed=True)
    gated = green.client.post(f"/api/decisions/{over_green['decision_id']}/resolutions", json={"choice": "pass"})
    assert gated.json()["overrode_red_checks"] is False


def test_runner_config_gate_submission_is_idempotent(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, nodes = _ingest(hub, _PLAIN_YAML)
    _claim_and_lease(hub, chunk_id)
    body = {"from_node_id": nodes["build"], "epoch": 1, "runner_id": "r1", "artifacts": [_BUILD_ARTIFACT]}
    hub.client.post(f"/api/fleet/chunks/{chunk_id}/decisions", json=body)
    hub.client.post(f"/api/fleet/chunks/{chunk_id}/decisions", json=body)  # replay (lost ack)
    # Exactly one decision open — the natural-key probe deduped the replay.
    assert len(hub.client.get("/api/decisions").json()["decisions"]) == 1


# --------------------------------------------------------------------------- #
# Requeue supersession


def test_requeue_closes_an_escalation_by_supersession(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, _ = _ingest(hub, _PLAIN_YAML)
    _claim_and_lease(hub, chunk_id)
    # Report an escalation (retries exhausted) — the chunk derives needs_human.
    assert report_escalation(hub, chunk_id, epoch=1, seq=2)["applied"] == [2]
    assert hub.client.get(f"/api/chunks/{chunk_id}").json()["status"] == "needs_human"

    # Requeue supersedes the escalation and releases the route -> the chunk is ready again.
    # (The requeue fact must post-date the escalation; advance the test clock past the tie.)
    hub.clock.advance(timedelta(seconds=1))
    rq = hub.client.post(f"/api/chunks/{chunk_id}/requeues")
    assert rq.status_code == 202, rq.text
    # The response is the transitioned chunk's summary, not a bare
    # `{"chunk_id": ...}`.
    assert rq.json()["chunk_id"] == chunk_id
    assert rq.json()["status"] == "ready"
    assert hub.client.get(f"/api/chunks/{chunk_id}").json()["status"] == "ready"
    # It re-enters the ready queue for a fresh claim at its current node.
    peek = hub.client.get("/api/queue").json()
    assert any(e["chunk_id"] == chunk_id for e in peek["entries"])


def test_requeue_on_a_non_escalated_chunk_is_409(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, _ = _ingest(hub, _PLAIN_YAML)
    _claim_and_lease(hub, chunk_id)  # running, not escalated
    resp = hub.client.post(f"/api/chunks/{chunk_id}/requeues")
    assert resp.status_code == 409


# --------------------------------------------------------------------------- #
# Detach


def test_detach_a_claimed_chunk_re_derives_ready_and_reenters_the_queue(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, _ = _ingest(hub, _PLAIN_YAML)
    _claim_and_lease(hub, chunk_id)
    # No clock.advance: route creation and release land at the same fixed instant. The
    # route-event seq tiebreak, not the timestamp, decides the tie.
    resp = hub.client.post(f"/api/chunks/{chunk_id}/detach")
    assert resp.status_code == 202, resp.text
    # The response is the transitioned chunk's summary, not a bare
    # `{"chunk_id": ...}`.
    assert resp.json()["chunk_id"] == chunk_id
    assert resp.json()["status"] == "ready"
    assert hub.client.get(f"/api/chunks/{chunk_id}").json()["status"] == "ready"
    # The detached chunk re-enters the ready queue, claimable at its current node.
    peek = hub.client.get("/api/queue").json()
    assert any(e["chunk_id"] == chunk_id for e in peek["entries"])


def test_detach_an_unknown_chunk_is_404(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    resp = hub.client.post("/api/chunks/does-not-exist/detach")
    assert resp.status_code == 404


def test_detach_a_ready_unclaimed_chunk_is_409(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, _ = _ingest(hub, _PLAIN_YAML)  # promoted (ready), never claimed -> no live route
    resp = hub.client.post(f"/api/chunks/{chunk_id}/detach")
    assert resp.status_code == 409


def test_detach_twice_is_409_the_second_time(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, _ = _ingest(hub, _PLAIN_YAML)
    _claim_and_lease(hub, chunk_id)
    first = hub.client.post(f"/api/chunks/{chunk_id}/detach")
    assert first.status_code == 202, first.text
    # The route is already released; detach is deliberately not silently idempotent.
    second = hub.client.post(f"/api/chunks/{chunk_id}/detach")
    assert second.status_code == 409


def test_detach_an_escalated_chunk_succeeds_and_the_escalation_survives(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, _ = _ingest(hub, _PLAIN_YAML)
    _claim_and_lease(hub, chunk_id)
    assert report_escalation(hub, chunk_id, epoch=1, seq=2)["applied"] == [2]
    assert hub.client.get(f"/api/chunks/{chunk_id}").json()["status"] == "needs_human"

    resp = hub.client.post(f"/api/chunks/{chunk_id}/detach")
    assert resp.status_code == 202, resp.text
    # The runner is released, but detach is not requeue: the escalation stays open.
    assert hub.client.get(f"/api/chunks/{chunk_id}").json()["status"] == "needs_human"


def test_requeue_of_a_detached_escalated_chunk_writes_no_route_release(tmp_path: Path) -> None:
    """Detach already released the route; the requeue that closes the escalation has none to release."""
    hub = build_hub(tmp_path)
    chunk_id, _ = _ingest(hub, _PLAIN_YAML)
    _claim_and_lease(hub, chunk_id)
    assert report_escalation(hub, chunk_id, epoch=1, seq=2)["applied"] == [2]
    assert hub.client.post(f"/api/chunks/{chunk_id}/detach").status_code == 202
    with hub.engine.connect() as conn:
        released_before = conn.execute(
            hub_scoped(sa.select(sa.func.count()).select_from(s.route_released))
        ).scalar_one()

    hub.clock.advance(timedelta(seconds=1))
    assert hub.client.post(f"/api/chunks/{chunk_id}/requeues").status_code == 202

    with hub.engine.connect() as conn:
        assert (
            conn.execute(hub_scoped(sa.select(sa.func.count()).select_from(s.route_released))).scalar_one()
            == released_before
        )
    assert released_before == 1
    assert hub.client.get(f"/api/chunks/{chunk_id}").json()["status"] == "ready"


def test_detach_publishes_chunk_changed_and_queue_changed(tmp_path: Path) -> None:
    """Detach publishes ``chunk-changed`` (carrying the re-derived status) followed by
    ``queue-changed`` — the same pair a requeue publishes."""
    hub = build_hub(tmp_path)
    chunk_id, _ = _ingest(hub, _PLAIN_YAML)
    _claim_and_lease(hub, chunk_id)
    # No clock.advance: the route creation and the release tie on timestamp.
    before = len(hub.events.snapshot())

    assert hub.client.post(f"/api/chunks/{chunk_id}/detach").status_code == 202

    published = hub.events.snapshot()[before:]
    assert [e.type for e in published] == ["chunk-changed", "queue-changed"]
    # chunk-changed carries the *re-derived* status, not the pre-detach one.
    assert f'"chunk_id": "{chunk_id}", "status": "ready"' in published[0].framed()


def test_reclaim_at_a_same_instant_tie_still_derives_running(tmp_path: Path) -> None:
    """The other half of the tie: a fresh claim landing at the exact instant of
    a prior release must not lose the live route — the route-event seq tiebreak, not the
    timestamp, is what keeps this a live route."""
    hub = build_hub(tmp_path)
    chunk_id, _ = _ingest(hub, _PLAIN_YAML)
    _claim_and_lease(hub, chunk_id)
    assert hub.client.post(f"/api/chunks/{chunk_id}/detach").status_code == 202
    assert hub.client.get(f"/api/chunks/{chunk_id}").json()["status"] == "ready"

    # No clock.advance: this claim's route.created ties the just-written route.released.
    reclaim = hub.client.post(
        "/api/fleet/routes",
        json={"chunk_id": chunk_id, "runner_id": "r2", "workspace_id": "w2", "environment_ids": ["e"]},
    )
    assert reclaim.status_code == 201, reclaim.text
    assert hub.client.get(f"/api/chunks/{chunk_id}").json()["status"] == "running"


def test_a_malformed_commit_pointer_is_refused_on_completion_and_decision(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, nodes = _ingest(hub, _PLAIN_YAML)
    _claim_and_lease(hub, chunk_id)
    bad = {k: v for k, v in _BUILD_ARTIFACT.items() if k != "commit_hash"}

    completion = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/completions", json=_completion(nodes["build"], choice="pass", artifacts=[bad])
    ).json()
    assert completion["outcome"] == "failure" and "commit_hash" in completion["detail"]

    decision = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/decisions",
        json={"from_node_id": nodes["build"], "epoch": 1, "runner_id": "r1", "artifacts": [bad]},
    ).json()
    assert decision["outcome"] == "failure" and "commit_hash" in decision["detail"]

    detail = hub.client.get(f"/api/chunks/{chunk_id}").json()
    assert detail["status"] == "running" and detail["artifacts"] == []
    assert hub.client.get("/api/decisions").json()["decisions"] == []


def test_a_decisions_choices_say_whether_taking_them_would_override_a_red_check(tmp_path: Path) -> None:
    (tmp_path / "red").mkdir()
    (tmp_path / "green").mkdir()
    _, _, over_red = _gate_with_checks(build_hub(tmp_path / "red"), passed=False)
    _, _, over_green = _gate_with_checks(build_hub(tmp_path / "green"), passed=True)

    red = {c["name"]: c["would_override_red_checks"] for c in over_red["choices"]}
    green = {c["name"]: c["would_override_red_checks"] for c in over_green["choices"]}

    assert red == {"pass": True, "fail": False}
    assert green == {"pass": False, "fail": False}


# --------------------------------------------------------------------------- #
# Requeue at a human gate


_ESCALATING_GATE_YAML = _GATE_YAML.replace(
    "        reject:\n          description: Send it back to build.\n          to: build\n",
    "        reject:\n          description: Send it back to build.\n          to: build\n"
    "        stuck:\n          description: No one can decide yet.\n          to: escalate\n",
)

_ENTRY_GATE_YAML = """
name: default-delivery
entry: signoff
nodes:
  signoff:
    executor: runner
    judgement:
      by: human
      choices:
        approve:
          description: Approved.
          to: done
        reject:
          description: Rejected.
          to: signoff
"""


def _detail(hub: HubHarness, chunk_id: str) -> dict[str, Any]:
    return hub.client.get(f"/api/chunks/{chunk_id}").json()


def _claim(hub: HubHarness, chunk_id: str) -> Any:
    return hub.client.post(
        "/api/fleet/routes",
        json={"chunk_id": chunk_id, "runner_id": "r1", "workspace_id": "w1", "environment_ids": ["e"]},
    )


def _requeue(hub: HubHarness, chunk_id: str) -> None:
    hub.clock.advance(timedelta(seconds=1))
    response = hub.client.post(f"/api/chunks/{chunk_id}/requeues")
    assert response.status_code == 202, response.text


def _resolve(hub: HubHarness, decision_id: str, choice: str) -> None:
    hub.clock.advance(timedelta(seconds=1))
    response = hub.client.post(f"/api/decisions/{decision_id}/resolutions", json={"choice": choice})
    assert response.status_code == 200, response.text


def _carry(hub: HubHarness, chunk_id: str, node_id: str, decision_id: str, *, choice: str, epoch: int) -> Any:
    return hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/completions",
        json=_completion(node_id, choice=choice, epoch=epoch, decision_id=decision_id),
    ).json()


def _arrive_at_gate(hub: HubHarness) -> tuple[str, dict[str, Any], str]:
    """Drive a chunk to the escalating gate; (chunk_id, nodes, the arrival's decision id)."""
    chunk_id, nodes = _ingest(hub, _ESCALATING_GATE_YAML)
    _claim_and_lease(hub, chunk_id)
    hub.client.post(f"/api/fleet/chunks/{chunk_id}/completions", json=_completion(nodes["build"], choice="pass"))
    return chunk_id, nodes, _detail(hub, chunk_id)["decision"]["decision_id"]


def _escalate_gate(hub: HubHarness, chunk_id: str, nodes: dict[str, Any], decision_id: str, *, epoch: int) -> None:
    _resolve(hub, decision_id, "stuck")
    carried = _carry(hub, chunk_id, nodes["approve-gate"], decision_id, choice="stuck", epoch=epoch)
    assert carried["outcome"] == "parked_at_gate", carried
    assert _detail(hub, chunk_id)["status"] == "needs_human"


def _assert_waiting_on_a_new_decision(hub: HubHarness, chunk_id: str, node_id: str, *, old: str, epoch: int) -> str:
    detail = _detail(hub, chunk_id)
    assert detail["status"] == "waiting_on_human"
    assert detail.get("escalation") is None
    decision_id = detail["decision"]["decision_id"]
    assert decision_id != old
    [listed] = hub.client.get("/api/decisions").json()["decisions"]
    assert (listed["decision_id"], listed["node_id"], listed["epoch"]) == (decision_id, node_id, epoch)
    assert all(e["chunk_id"] != chunk_id for e in hub.client.get("/api/queue").json()["entries"])
    assert _claim(hub, chunk_id).status_code == 409
    return decision_id


def test_requeue_at_an_escalated_gate_reopens_its_decision_and_resolving_it_moves_the_chunk_on(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, nodes, first = _arrive_at_gate(hub)
    _escalate_gate(hub, chunk_id, nodes, first, epoch=1)
    since = hub.events.latest_id()

    _requeue(hub, chunk_id)

    second = _assert_waiting_on_a_new_decision(hub, chunk_id, nodes["approve-gate"], old=first, epoch=1)
    [opened] = [e for e in emitted_events(hub, since=since) if e["event"] == "decision-opened"]
    assert json.loads(opened["data"])["decision_id"] == second

    _resolve(hub, second, "approve")
    claim = _claim(hub, chunk_id)
    assert claim.status_code == 201, claim.text
    stale = _carry(hub, chunk_id, nodes["approve-gate"], first, choice="stuck", epoch=2)
    assert stale["outcome"] == "failure", stale
    carried = _carry(hub, chunk_id, nodes["approve-gate"], second, choice="approve", epoch=2)
    assert carried["outcome"] != "failure", carried
    assert _detail(hub, chunk_id)["current_node_id"] == nodes["deliver"]


def test_a_second_escalate_and_requeue_round_reopens_the_gate_again(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, nodes, first = _arrive_at_gate(hub)
    _escalate_gate(hub, chunk_id, nodes, first, epoch=1)
    _requeue(hub, chunk_id)
    second = _detail(hub, chunk_id)["decision"]["decision_id"]
    _resolve(hub, second, "stuck")
    assert _claim(hub, chunk_id).status_code == 201
    assert _carry(hub, chunk_id, nodes["approve-gate"], second, choice="stuck", epoch=2)["outcome"] != "failure"
    assert _detail(hub, chunk_id)["status"] == "needs_human"

    _requeue(hub, chunk_id)

    _assert_waiting_on_a_new_decision(hub, chunk_id, nodes["approve-gate"], old=second, epoch=2)


def test_requeue_of_a_never_moved_chunk_escalated_at_a_human_entry_node_opens_its_decision(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, nodes = _ingest(hub, _ENTRY_GATE_YAML)
    _claim_and_lease(hub, chunk_id)
    assert report_escalation(hub, chunk_id, epoch=1, seq=2)["applied"] == [2]

    _requeue(hub, chunk_id)

    _assert_waiting_on_a_new_decision(hub, chunk_id, nodes["signoff"], old="", epoch=1)


def test_requeue_at_a_node_the_graph_does_not_carry_opens_nothing_and_still_requeues(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = build_hub(tmp_path)
    chunk_id, _ = _ingest(hub, _ENTRY_GATE_YAML)  # an entry-node fallback would open a decision here
    _claim_and_lease(hub, chunk_id)
    assert report_escalation(hub, chunk_id, epoch=1, seq=2)["applied"] == [2]

    def nowhere(_facts: ChunkFacts, _graph: Graph) -> None:
        return None

    monkeypatch.setattr(ChunkFacts, "current_node", nowhere)

    _requeue(hub, chunk_id)

    assert _detail(hub, chunk_id)["status"] == "ready"
    assert hub.client.get("/api/decisions").json()["decisions"] == []


@pytest.mark.parametrize("resolved", [False, True])
def test_requeue_adds_no_decision_to_a_gate_visit_still_holding_one(tmp_path: Path, resolved: bool) -> None:
    hub = build_hub(tmp_path)
    chunk_id, _, first = _arrive_at_gate(hub)
    if resolved:
        _resolve(hub, first, "approve")
    hub.clock.advance(timedelta(seconds=1))
    # A later epoch of the same visit, so only the visit rule — not the (node, epoch) key — withholds a second one.
    report_lease(hub, chunk_id, epoch=2, seq=2)
    assert report_escalation(hub, chunk_id, epoch=2, seq=3)["applied"] == [3]

    _requeue(hub, chunk_id)

    assert chunk_rows(hub, s.decisions, chunk_id) == 1
    assert _detail(hub, chunk_id)["status"] == ("ready" if resolved else "waiting_on_human")


def test_requeue_after_a_runner_gate_chose_escalate_opens_no_decision_at_the_worker_node(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    yaml_body = _PLAIN_YAML.replace(
        "        fail:\n          description: Incomplete.\n          to: build\n  deliver:",
        "        fail:\n          description: Incomplete.\n          to: escalate\n  deliver:",
    )
    chunk_id, nodes = _ingest(hub, yaml_body)
    _claim_and_lease(hub, chunk_id)
    body = {"from_node_id": nodes["build"], "epoch": 1, "runner_id": "r1", "artifacts": [_BUILD_ARTIFACT]}
    assert hub.client.post(f"/api/fleet/chunks/{chunk_id}/decisions", json=body).status_code == 200
    decision_id = _detail(hub, chunk_id)["decision"]["decision_id"]
    _resolve(hub, decision_id, "fail")
    assert _carry(hub, chunk_id, nodes["build"], decision_id, choice="fail", epoch=1)["outcome"] != "failure"

    _requeue(hub, chunk_id)

    assert _detail(hub, chunk_id)["status"] == "ready"
    assert chunk_rows(hub, s.decisions, chunk_id) == 1
