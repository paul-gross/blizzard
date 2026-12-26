"""HTTP coverage for same-graph and cross-graph chunk restarts."""

from __future__ import annotations

import contextlib
import json
from datetime import timedelta
from pathlib import Path
from typing import Any, TypedDict, Unpack, cast

import httpx2
import pytest

from tests.support.acts import person
from tests.support.scaffolding import (
    HubHarness,
    assert_all_timestamps_utc,
    build_hub,
    chunk_stores,
    chunk_unit,
    emitted_events,
    hub_store_connections,
    ingest,
    report_lease,
)
from winter_fleet.foundation.node_steps import Executor, SessionMode
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.hub.domain.chunk.model import Movement, MovementKind, WorkRef, decide_close_enqueue
from winter_fleet.hub.domain.chunk.ports.escalations import (
    IReadChunkEscalationsRepository,
    IWriteChunkEscalationsRepository,
)
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.fence import EpochAdmission
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository, IWriteChunkRecordRepository
from winter_fleet.hub.domain.chunk.ports.route import IReadChunkRouteRepository
from winter_fleet.hub.domain.graph.model import IReadGraphRepository
from winter_fleet.hub.domain.operations import restart
from winter_fleet.hub.domain.operations.edit import EditService
from winter_fleet.hub.domain.operations.restart import SUPERSEDED_ANSWER, RestartGraphPinChanged, RestartService
from winter_fleet.runner.hub.internal.http_hub import chunk_state
from winter_fleet.runner.lifecycle.model import HeldChunkMove, held_chunk_move, owns_node_entry
from winter_fleet.tools.invariants import hub_invariants
from winter_fleet.wire.chunk import ChunkStatusView

_POINTER = {"source": "default", "ref": "12"}

_YAML = """
name: default-delivery
entry: plan
sessions:
  main:
    model: [blizzard:advanced]
    effort: high
    compaction_window: "120000"
nodes:
  plan:
    executor: runner
    session: fresh:main
    prompt: Plan it.
    judgement:
      prompt: Assess the plan.
      choices:
        pass:
          description: Planned.
          to: build
  build:
    executor: runner
    session: resume:main
    prompt: Build it.
    judgement:
      prompt: Assess the build.
      choices:
        pass:
          description: Built.
          to: done
        fail:
          description: Incomplete.
          to: build
"""

_GATE_YAML = """
name: default-delivery
entry: build
nodes:
  build:
    executor: runner
    prompt: Build it.
    judgement:
      prompt: Assess the build.
      choices:
        pass:
          description: Built.
          to: signoff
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
          to: build
"""


_TARGET_YAML = """
name: hardened-delivery
entry: build
sessions:
  main:
    model: [blizzard:basic]
    effort: low
    compaction_window: "40000"
nodes:
  build:
    executor: runner
    session: resume:main
    prompt: Build it, carefully.
    judgement:
      prompt: Assess the build.
      choices:
        pass:
          description: Built.
          to: done
  audit:
    executor: runner
    prompt: Audit it.
    judgement:
      prompt: Assess the audit.
      choices:
        pass:
          description: Audited.
          to: done
"""


def _claim(hub: HubHarness, chunk_id: str, *, epoch: int = 1) -> None:
    resp = hub.client.post(
        "/api/fleet/routes",
        json={"chunk_id": chunk_id, "runner_id": "r1", "workspace_id": "w1", "environment_ids": ["env-a"]},
    )
    assert resp.status_code == 201, resp.text
    report_lease(hub, chunk_id, epoch=epoch, seq=epoch)


def _mint(hub: HubHarness, yaml: str = _YAML) -> str:
    """A running chunk on ``yaml``'s graph, leased at epoch 1 — the pre-restart state."""
    assert hub.client.post("/api/graphs", json={"definition_yaml": yaml}).status_code == 201
    chunk_id = ingest(hub, [_POINTER])
    _claim(hub, chunk_id)
    return chunk_id


def _detail(hub: HubHarness, chunk_id: str) -> dict[str, Any]:
    resp = hub.client.get(f"/api/chunks/{chunk_id}")
    assert resp.status_code == 200, resp.text
    return resp.json()


class _RestartBody(TypedDict, total=False):
    node: str
    by: str
    to_graph: str


def _restart(hub: HubHarness, chunk_id: str, **body: Unpack[_RestartBody]) -> httpx2.Response:
    return hub.client.post(f"/api/chunks/{chunk_id}/restart", json=body)


def test_restart_records_the_move_and_bumps_the_epoch(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub)
    before = _detail(hub, chunk_id)

    resp = _restart(hub, chunk_id)

    assert resp.status_code == 202, resp.text
    detail = _detail(hub, chunk_id)
    assert detail["current_node_id"] == before["current_node_id"]
    assert detail["latest_epoch"] == 2
    assert detail["status"] == "running"
    assert_all_timestamps_utc(detail)


def test_restart_onto_another_node_lands_the_chunk_there(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub)

    assert _restart(hub, chunk_id, node="build").status_code == 202

    assert _detail(hub, chunk_id)["current_node_name"] == "build"


def test_the_move_is_a_durable_fact_distinguishable_from_a_transition(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub)

    _restart(hub, chunk_id, node="build", by="ada")

    detail = _detail(hub, chunk_id)
    assert detail["history"] == []  # no transition was invented for the move
    assert len(detail["restarts"]) == 1
    move = detail["restarts"][0]
    assert move["to_node_name"] == "build"
    assert move["restarted_by"] == "operator"
    assert move["epoch"] == 2


def test_restart_rejects_a_node_absent_from_the_chunks_graph(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub)

    resp = _restart(hub, chunk_id, node="deploy")

    assert resp.status_code == 409, resp.text
    assert "deploy" in resp.json()["detail"]
    assert _detail(hub, chunk_id)["latest_epoch"] == 1  # refused before anything was written


def test_restart_is_404_for_an_unknown_chunk(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    assert _restart(hub, "ch_nope").status_code == 404


def test_restart_refuses_a_terminal_chunk(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub)
    assert hub.client.post(f"/api/chunks/{chunk_id}/stop", json={"by": "operator"}).status_code == 202

    resp = _restart(hub, chunk_id)

    assert resp.status_code == 409, resp.text
    assert _detail(hub, chunk_id)["status"] == "stopped"


def test_a_preempted_workers_completion_is_rejected_by_the_stale_epoch_fence(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub)
    node_id = _detail(hub, chunk_id)["current_node_id"]

    assert _restart(hub, chunk_id).status_code == 202

    resp = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/completions",
        json={"choice": "pass", "epoch": 1, "runner_id": "r1", "from_node_id": node_id, "artifacts": []},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["outcome"] == "failure"
    assert body["detail"] == "stale epoch 1; chunk is at 2"
    assert _detail(hub, chunk_id)["current_node_name"] == "plan"  # the chunk never advanced


def test_restart_answers_an_open_ask_with_the_fixed_system_answer(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub)
    asked = hub.client.post(
        "/api/questions",
        json={
            "question_id": "qn_1",
            "chunk_id": chunk_id,
            "runner_id": "r1",
            "epoch": 1,
            "question": "which branch?",
            "options": [],
            "asked_at": "2026-07-13T12:00:00+00:00",
        },
    )
    assert asked.status_code == 201, asked.text
    assert _detail(hub, chunk_id)["status"] == "waiting_on_human"

    assert _restart(hub, chunk_id).status_code == 202

    detail = _detail(hub, chunk_id)
    assert detail["status"] == "running"
    question = detail["questions"][0]
    assert question["answered"] is True
    assert question["answer"] == SUPERSEDED_ANSWER
    assert question["superseded"] is True
    assert question["delivered"] is False
    assert hub.client.get("/api/fleet/questions/qn_1").json()["superseded"] is True


def test_a_persons_own_answer_outranks_the_moves(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub)
    hub.client.post(
        "/api/questions",
        json={
            "question_id": "qn_1",
            "chunk_id": chunk_id,
            "runner_id": "r1",
            "epoch": 1,
            "question": "which branch?",
            "options": [],
            "asked_at": "2026-07-13T12:00:00+00:00",
        },
    )
    assert hub.client.post("/api/questions/qn_1/answers", json={"answer": "main"}).status_code == 201

    assert _restart(hub, chunk_id).status_code == 202

    assert _detail(hub, chunk_id)["questions"][0]["answer"] == "main"


def test_restart_closes_an_open_gate_decision(tmp_path: Path) -> None:
    """Resolution without an invented choice leaves no downstream transition."""
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub, _GATE_YAML)
    build_node = _detail(hub, chunk_id)["current_node_id"]
    parked = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/completions",
        json={"choice": "pass", "epoch": 1, "runner_id": "r1", "from_node_id": build_node, "artifacts": []},
    )
    assert parked.json()["outcome"] == "parked_at_gate", parked.text
    assert _detail(hub, chunk_id)["status"] == "waiting_on_human"

    assert _restart(hub, chunk_id, node="build").status_code == 202

    detail = _detail(hub, chunk_id)
    assert detail["status"] == "running"
    assert detail["decision"] is None  # nothing is left for the runner to act on
    assert detail["restarts"][0]["decision_id"] is not None


def test_restart_at_the_gate_opens_a_new_visit_and_refuses_its_old_resolution(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub, _GATE_YAML)
    build = _detail(hub, chunk_id)["current_node_id"]
    hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/completions",
        json={"choice": "pass", "epoch": 1, "runner_id": "r1", "from_node_id": build, "artifacts": []},
    )
    previous = _detail(hub, chunk_id)["decision"]["decision_id"]
    gate = _detail(hub, chunk_id)["current_node_id"]
    assert hub.client.post(f"/api/decisions/{previous}/resolutions", json={"choice": "reject"}).status_code == 200

    assert _restart(hub, chunk_id).status_code == 202
    detail = _detail(hub, chunk_id)
    current = detail["decision"]["decision_id"]
    assert detail["status"] == "waiting_on_human"
    assert detail["decision"]["epoch"] == 2 and current != previous
    assert [d["decision_id"] for d in hub.client.get("/api/decisions").json()["decisions"]] == [current]
    stale = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/completions",
        json={
            "choice": "reject",
            "epoch": 2,
            "runner_id": "r1",
            "from_node_id": gate,
            "decision_id": previous,
            "artifacts": [],
        },
    )
    assert stale.json()["outcome"] == "failure" and "current visit" in stale.json()["detail"]
    assert _detail(hub, chunk_id)["history"] == detail["history"]
    assert hub.client.post(f"/api/decisions/{current}/resolutions", json={"choice": "reject"}).status_code == 200
    accepted = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/completions",
        json={
            "choice": "reject",
            "epoch": 2,
            "runner_id": "r1",
            "from_node_id": gate,
            "decision_id": current,
            "artifacts": [],
        },
    )
    assert accepted.json()["outcome"] == "next", accepted.text


def test_unclaimed_restart_onto_a_gate_opens_its_decision(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    assert hub.client.post("/api/graphs", json={"definition_yaml": _GATE_YAML}).status_code == 201
    chunk_id = ingest(hub, [_POINTER])

    assert _restart(hub, chunk_id, node="signoff").status_code == 202
    detail = _detail(hub, chunk_id)
    assert detail["status"] == "waiting_on_human"
    assert detail["decision"]["epoch"] == detail["latest_epoch"] == 1
    assert len(hub.client.get("/api/decisions").json()["decisions"]) == 1


def test_the_restart_rolls_back_when_the_gate_open_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = build_hub(tmp_path)
    assert hub.client.post("/api/graphs", json={"definition_yaml": _GATE_YAML}).status_code == 201
    chunk_id = ingest(hub, [_POINTER])
    before = _detail(hub, chunk_id)

    def _refuse(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("gate arrival refused")

    monkeypatch.setattr(restart, "open_graph_gate_on_arrival", _refuse)
    with contextlib.suppress(RuntimeError):
        _restart(hub, chunk_id, node="signoff")

    after = _detail(hub, chunk_id)
    assert after["current_node_name"] == before["current_node_name"] != "signoff"
    assert after["latest_epoch"] == before["latest_epoch"]


def test_restart_closes_a_resolved_decision_the_runner_has_not_acted_on(tmp_path: Path) -> None:
    """A resolved-but-unconsumed gate decision is closed by the restart, so the runner cannot resolve it later."""
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub, _GATE_YAML)
    build_node = _detail(hub, chunk_id)["current_node_id"]
    parked = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/completions",
        json={"choice": "pass", "epoch": 1, "runner_id": "r1", "from_node_id": build_node, "artifacts": []},
    )
    assert parked.json()["outcome"] == "parked_at_gate", parked.text
    decision_id = _detail(hub, chunk_id)["decision"]["decision_id"]
    resolved = hub.client.post(f"/api/decisions/{decision_id}/resolutions", json={"choice": "approve"})
    assert resolved.status_code < 300, resolved.text

    assert _restart(hub, chunk_id, node="build").status_code == 202

    detail = _detail(hub, chunk_id)
    assert detail["restarts"][0]["decision_id"] == decision_id
    assert detail["decision"] is None
    open_ids = [d["decision_id"] for d in hub.client.get("/api/decisions").json()["decisions"]]
    assert decision_id not in open_ids
    statuses = hub.client.get("/api/fleet/chunk-statuses", params={"chunk_id": [chunk_id]})
    view = chunk_state(ChunkStatusView.model_validate(statuses.json()[0]))
    assert view.decision is None
    move = held_chunk_move(
        view,
        runner_id="r1",
        local_latest_epoch=1,
        lease_in_binding_tenure=True,
        taken_over=False,
    )
    assert move == HeldChunkMove.HOLD
    assert owns_node_entry(view, local_epoch=1, open_escalation_epoch=None, lease_in_binding_tenure=True)


def test_restart_supersedes_an_open_escalation(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub)
    with chunk_unit(hub_store_connections(hub.engine), chunk_id) as unit:
        cast(IWriteChunkEscalationsRepository, hub.default_adapter(IReadChunkEscalationsRepository)).record_escalation(
            chunk_id,
            epoch=1,
            takeover_command="resume it",
            at=hub.clock.now(),
            wrapped_takeover_command="",
            admission=EpochAdmission.AT_OR_ABOVE,
            terminal=False,
            cause=None,
            detail=None,
            transaction=unit,
        )
    assert _detail(hub, chunk_id)["status"] == "needs_human"

    hub.clock.advance(timedelta(seconds=1))
    assert _restart(hub, chunk_id).status_code == 202

    detail = _detail(hub, chunk_id)
    assert detail["status"] == "running"
    assert detail["escalation"] is None


def test_artifacts_from_the_superseded_step_stay_readable(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub)
    plan_node = _detail(hub, chunk_id)["current_node_id"]
    advanced = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/completions",
        json={
            "choice": "pass",
            "epoch": 1,
            "runner_id": "r1",
            "from_node_id": plan_node,
            "artifacts": [{"kind": "asset", "name": "notes", "content": "half a plan"}],
        },
    )
    assert advanced.json()["outcome"] == "next", advanced.text

    assert _restart(hub, chunk_id, node="plan").status_code == 202

    artifacts = _detail(hub, chunk_id)["artifacts"]
    assert [(a["name"], a["content"]) for a in artifacts] == [("notes", "half a plan")]


def test_restart_works_on_a_chunk_with_no_live_lease(tmp_path: Path) -> None:
    """An unclaimed ready chunk can move before the next claim."""
    hub = build_hub(tmp_path)
    assert hub.client.post("/api/graphs", json={"definition_yaml": _YAML}).status_code == 201
    chunk_id = ingest(hub, [_POINTER])
    assert _detail(hub, chunk_id)["status"] == "ready"

    assert _restart(hub, chunk_id, node="build").status_code == 202

    detail = _detail(hub, chunk_id)
    assert detail["status"] == "ready"
    assert detail["current_node_name"] == "build"
    assert detail["latest_epoch"] == 1


def test_the_envelope_after_a_restart_declares_a_fresh_session(tmp_path: Path) -> None:
    """The forced visit overrides ``resume:main`` without losing its config stamps."""
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub)

    assert _restart(hub, chunk_id, node="build").status_code == 202

    node = hub.client.get(f"/api/fleet/chunks/{chunk_id}/envelope").json()["node"]
    assert node["node_name"] == "build"
    assert node["session"] == SessionMode.FRESH.value
    assert node["session_name"] == "main"
    assert node["session_model"] == ["blizzard:advanced"]
    assert node["session_effort"] == "high"
    assert node["session_compaction_window"] == "120000"


def test_a_transition_off_the_forced_visit_restores_the_declared_session_mode(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub)
    assert _restart(hub, chunk_id, node="build").status_code == 202
    build_node = _detail(hub, chunk_id)["current_node_id"]

    report_lease(hub, chunk_id, epoch=3, seq=2)  # the re-entry mints above the move's own fence
    advanced = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/completions",
        json={"choice": "fail", "epoch": 3, "runner_id": "r1", "from_node_id": build_node, "artifacts": []},
    )
    assert advanced.json()["outcome"] == "next", advanced.text

    node = hub.client.get(f"/api/fleet/chunks/{chunk_id}/envelope").json()["node"]
    assert node["session"] == SessionMode.RESUME.value


def test_restart_publishes_a_chunk_changed_frame_naming_its_own_cause(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub)
    since = hub.events.latest_id()

    assert _restart(hub, chunk_id).status_code == 202

    events = emitted_events(hub, since=since)
    assert "queue-changed" in [e["event"] for e in events]
    changed = [json.loads(e["data"]) for e in events if e["event"] == "chunk-changed"]
    assert [c["cause"] for c in changed] == ["restarted"]


def test_restart_defaults_a_never_moved_chunk_to_its_graphs_entry_node(tmp_path: Path) -> None:
    """With no prior move, an omitted node resolves to the graph's entry."""
    hub = build_hub(tmp_path)
    assert hub.client.post("/api/graphs", json={"definition_yaml": _YAML}).status_code == 201
    chunk_id = ingest(hub, [_POINTER])

    assert _restart(hub, chunk_id).status_code == 202

    assert _detail(hub, chunk_id)["current_node_name"] == "plan"


def test_restart_refuses_a_chunk_standing_on_a_node_its_graph_does_not_carry(tmp_path: Path) -> None:
    """An absent current node must not silently rewind the chunk to entry."""
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub, _GATE_YAML)  # entry `build`, no `plan` node
    assert hub.client.post("/api/graphs", json={"definition_yaml": _YAML}).status_code == 201
    build_node = _detail(hub, chunk_id)["current_node_id"]
    advanced = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/completions",
        json={"choice": "pass", "epoch": 1, "runner_id": "r1", "from_node_id": build_node, "artifacts": []},
    )
    assert advanced.json()["outcome"] == "parked_at_gate", advanced.text
    signoff_node = _detail(hub, chunk_id)["current_node_id"]
    # Re-pin the chunk to a graph carrying no such node — the store's own repin, which the
    # HTTP edit path refuses for a moved chunk.
    pinned = _detail(hub, chunk_id)["graph_id"]
    other = next(g["graph_id"] for g in hub.client.get("/api/graphs").json() if g["graph_id"] != pinned)
    with chunk_unit(hub_store_connections(hub.engine), chunk_id) as tx:
        cast(IWriteChunkRecordRepository, hub.default_adapter(IReadChunkRecordRepository)).set_graph(
            chunk_id, graph_id=other, transaction=tx
        )

    resp = _restart(hub, chunk_id)

    assert resp.status_code == 409, resp.text
    assert signoff_node in resp.json()["detail"]
    assert _detail(hub, chunk_id)["latest_epoch"] == 1  # refused before anything was written


def test_a_restart_mid_hub_node_run_fences_out_that_nodes_exit_transition(tmp_path: Path) -> None:
    """A restart during a hub run fences that run's later exit transition."""
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub)
    plan_node = _detail(hub, chunk_id)["current_node_id"]  # the node the hub run entered at epoch 1

    assert _restart(hub, chunk_id, node="build").status_code == 202
    build_node = _detail(hub, chunk_id)["current_node_id"]

    stores = chunk_stores(hub.engine, hub.clock)
    with chunk_unit(hub_store_connections(hub.engine), chunk_id) as tx:
        wrote = stores.hub_exec.record_hub_step_transition(
            chunk_id,
            from_node_id=plan_node,
            to_node_id=build_node,
            choice_name="success",
            epoch=2,  # the run's own hub epoch, minted from the epoch it read before the move
            runner_id="hub",
            transition_id="tr_fenced",
            at=hub.clock.now(),
            artifacts=[],
            release_route=False,
            admission=EpochAdmission.ABOVE,
            terminal=False,
            close_decision=decide_close_enqueue([WorkRef(**_POINTER)], lambda _: True),
            transaction=tx,
            starts_next=False,
        ).wrote

    assert wrote is False
    detail = _detail(hub, chunk_id)
    assert detail["history"] == []
    assert detail["current_node_name"] == "build"  # still where the operator put it


def test_an_uncontested_hub_node_exit_still_records(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub)
    plan_node = _detail(hub, chunk_id)["current_node_id"]

    stores = chunk_stores(hub.engine, hub.clock)
    with chunk_unit(hub_store_connections(hub.engine), chunk_id) as tx:
        wrote = stores.hub_exec.record_hub_step_transition(
            chunk_id,
            from_node_id=plan_node,
            to_node_id="done",
            choice_name="success",
            epoch=2,
            runner_id="hub",
            transition_id="tr_landed",
            at=hub.clock.now(),
            artifacts=[],
            release_route=True,
            admission=EpochAdmission.ABOVE,
            terminal=False,
            close_decision=decide_close_enqueue([WorkRef(**_POINTER)], lambda _: True),
            transaction=tx,
            starts_next=False,
        ).wrote

    assert wrote is True
    assert _detail(hub, chunk_id)["status"] == "done"


# The eager cross-graph move (#371) — `--to-graph`, the counterpart of `migrate`'s intent.
# --------------------------------------------------------------------------- #


def _target_graph(hub: HubHarness) -> str:
    """Mint the second graph the cross-graph move lands on, and hand back its id."""
    resp = hub.client.post("/api/graphs", json={"definition_yaml": _TARGET_YAML})
    assert resp.status_code == 201, resp.text
    return resp.json()["graph_id"]


def test_a_cross_graph_restart_repins_the_chunk_and_lands_it_by_name(tmp_path: Path) -> None:
    """The chunk is on the target graph, at the node its own current node's name matched."""
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub)
    assert _restart(hub, chunk_id, node="build").status_code == 202  # stand it on `build`
    target = _target_graph(hub)

    resp = _restart(hub, chunk_id, to_graph=target)

    assert resp.status_code == 202, resp.text
    detail = _detail(hub, chunk_id)
    assert detail["graph_id"] == target
    assert detail["current_node_name"] == "build"
    assert detail["latest_epoch"] == 3


def test_cross_graph_restart_onto_gate_opens_target_decision(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub, _GATE_YAML)
    target_yaml = _GATE_YAML.replace("name: default-delivery", "name: target-delivery")
    target = hub.client.post("/api/graphs", json={"definition_yaml": target_yaml}).json()["graph_id"]

    assert _restart(hub, chunk_id, node="signoff", to_graph=target).status_code == 202
    detail = _detail(hub, chunk_id)
    assert detail["graph_id"] == target
    assert detail["status"] == "waiting_on_human"
    assert detail["decision"]["node_name"] == "signoff"
    assert detail["decision"]["epoch"] == detail["latest_epoch"]


def test_a_cross_graph_restart_keeps_the_holding_runners_route(tmp_path: Path) -> None:
    """The re-pin releases nothing: the runner holding the chunk keeps it and re-enters."""
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub)
    target = _target_graph(hub)

    assert _restart(hub, chunk_id, to_graph=target).status_code == 202

    route = hub.default_adapter(IReadChunkRouteRepository).route_of(chunk_id)
    assert route is not None
    assert route.runner_id == "r1"


def test_a_same_graph_restart_refuses_a_graph_that_changed_since_the_caller_loaded_it(tmp_path: Path) -> None:
    """Under the row lock, a concurrent re-pin invalidates the stale graph argument."""
    hub = build_hub(tmp_path)
    assert hub.client.post("/api/graphs", json={"definition_yaml": _YAML}).status_code == 201
    chunk_id = ingest(hub, [_POINTER])  # left unclaimed: `set_graph` admits pre-claim statuses only
    stale_chunk = hub.default_adapter(IReadChunkRecordRepository).get(chunk_id)
    assert stale_chunk is not None
    stale_graph = hub.default_adapter(IReadGraphRepository).get(stale_chunk.graph_id)
    assert stale_graph is not None
    target_id = _target_graph(hub)
    target_graph = hub.default_adapter(IReadGraphRepository).get(target_id)
    assert target_graph is not None
    hub.default_adapter(EditService).set_graph(
        stale_chunk, graph=target_graph, by=person()
    )  # a concurrent edit re-pins it

    with pytest.raises(RestartGraphPinChanged):
        hub.default_adapter(RestartService).restart(
            stale_chunk, stale_graph, node_name=None, by=person("operator"), to_graph=None
        )

    # Refused writing nothing.
    assert _detail(hub, chunk_id)["restarts"] == []


def test_the_move_records_a_migration_fact_and_a_restart_fact(tmp_path: Path) -> None:
    """Each half is owned by the family that owns its meaning, at one shared epoch."""
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub)
    assert _restart(hub, chunk_id, node="plan").status_code == 202  # a real node to depart from
    source = _detail(hub, chunk_id)["graph_id"]
    target = _target_graph(hub)

    assert _restart(hub, chunk_id, node="audit", to_graph=target).status_code == 202

    detail = _detail(hub, chunk_id)
    migration = detail["migrations"][0]
    assert (migration["from_graph_id"], migration["to_graph_id"], migration["source"]) == (source, target, "restart")
    assert (migration["from_node_name"], migration["landed_node_name"]) == ("plan", "audit")
    restart = detail["restarts"][-1]
    assert (restart["graph_id"], restart["from_graph_id"], restart["epoch"]) == (target, source, 3)
    assert (restart["from_node_name"], restart["to_node_name"]) == ("plan", "audit")
    assert detail["history"] == []  # still no transition was invented for either half


def test_the_restart_is_the_movement_the_chunk_stands_on(tmp_path: Path) -> None:
    """Both halves land at one instant and one epoch, and the restart is the newer kind."""
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub)
    target = _target_graph(hub)

    assert _restart(hub, chunk_id, node="audit", to_graph=target).status_code == 202

    facts = hub.default_adapter(IReadChunkFactsRepository).load_facts(chunk_id)
    assert facts is not None
    migration, restart = facts.migrations[0], facts.restarts[0]
    assert (migration.recorded_at, migration.epoch) == (restart.recorded_at, restart.epoch)
    assert facts.latest_movement() == Movement(
        MovementKind.RESTART, restart.to_node_id, Executor.RUNNER, restart.graph_id
    )
    assert facts.entered_by_restart() is True


def test_the_re_entered_node_stamps_the_target_graphs_declarations(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub)
    assert _restart(hub, chunk_id, node="build").status_code == 202
    before = hub.client.get(f"/api/fleet/chunks/{chunk_id}/envelope").json()["node"]
    assert (before["session_model"], before["session_effort"]) == (["blizzard:advanced"], "high")
    target = _target_graph(hub)

    assert _restart(hub, chunk_id, to_graph=target).status_code == 202

    node = hub.client.get(f"/api/fleet/chunks/{chunk_id}/envelope").json()["node"]
    assert node["session"] == SessionMode.FRESH.value
    assert (node["session_model"], node["session_effort"]) == (["blizzard:basic"], "low")
    assert node["session_compaction_window"] == "40000"


def test_the_claiming_runner_also_gets_the_target_graphs_stamps(tmp_path: Path) -> None:
    """The claim path resolves the pin itself, so an unleased chunk carries the move too."""
    hub = build_hub(tmp_path)
    assert hub.client.post("/api/graphs", json={"definition_yaml": _YAML}).status_code == 201
    chunk_id = ingest(hub, [_POINTER])
    target = _target_graph(hub)

    assert _restart(hub, chunk_id, node="build", to_graph=target).status_code == 202

    claimed = hub.client.post(
        "/api/fleet/routes",
        json={"chunk_id": chunk_id, "runner_id": "r1", "workspace_id": "w1", "environment_ids": ["env-a"]},
    )
    assert claimed.status_code == 201, claimed.text
    node = claimed.json()["envelope"]["node"]
    assert (node["node_name"], node["session_compaction_window"]) == ("build", "40000")


def test_the_move_clears_a_standing_intended_migration(tmp_path: Path) -> None:
    """An eager move supersedes a parked one rather than leaving it to fire later."""
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub)
    target = _target_graph(hub)
    patched = hub.client.patch(f"/api/chunks/{chunk_id}", json={"intended_migration": {"to_graph": target}})
    assert patched.status_code == 202, patched.text
    assert _detail(hub, chunk_id)["intended_migration"] is not None

    assert _restart(hub, chunk_id, node="audit", to_graph=target).status_code == 202

    assert _detail(hub, chunk_id)["intended_migration"] is None


def test_the_preempted_workers_completion_cannot_land(tmp_path: Path) -> None:
    """A displaced worker's completion cannot land across the re-pin."""
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub)
    node_id = _detail(hub, chunk_id)["current_node_id"]
    target = _target_graph(hub)

    assert _restart(hub, chunk_id, node="audit", to_graph=target).status_code == 202

    resp = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/completions",
        json={"choice": "pass", "epoch": 1, "runner_id": "r1", "from_node_id": node_id, "artifacts": []},
    )
    assert resp.json()["outcome"] == "failure", resp.text
    detail = _detail(hub, chunk_id)
    assert (detail["current_node_name"], detail["history"]) == ("audit", [])


def test_a_level_epoch_completion_is_fenced_rather_than_answered_migrated(tmp_path: Path) -> None:
    """A level-epoch completion must be fenced, not treated as a migration replay."""
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub)
    assert _restart(hub, chunk_id, node="build").status_code == 202  # stand it on a real node
    departed = _detail(hub, chunk_id)["current_node_id"]
    target = _target_graph(hub)

    assert _restart(hub, chunk_id, to_graph=target).status_code == 202  # mints epoch 3

    resp = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/completions",
        json={"choice": "pass", "epoch": 3, "runner_id": "r1", "from_node_id": departed, "artifacts": []},
    )
    assert resp.json()["outcome"] == "failure", resp.text
    detail = _detail(hub, chunk_id)
    assert (detail["graph_id"], detail["current_node_name"], detail["history"]) == (target, "build", [])


def test_a_never_moved_chunk_lands_on_the_targets_entry_node(tmp_path: Path) -> None:
    """It stands on nowhere, so the entry is where it would have started — on either graph."""
    hub = build_hub(tmp_path)
    assert hub.client.post("/api/graphs", json={"definition_yaml": _YAML}).status_code == 201
    chunk_id = ingest(hub, [_POINTER])
    target = _target_graph(hub)

    assert _restart(hub, chunk_id, to_graph=target).status_code == 202

    assert _detail(hub, chunk_id)["current_node_name"] == "build"


def test_the_move_can_name_its_target_graph_by_name(tmp_path: Path) -> None:
    """A graph id or a graph name, resolved the way an intended migration's target is."""
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub)
    target = _target_graph(hub)

    assert _restart(hub, chunk_id, node="audit", to_graph="hardened-delivery").status_code == 202

    assert _detail(hub, chunk_id)["graph_id"] == target


def test_the_stores_invariants_hold_over_the_move(tmp_path: Path) -> None:
    """The re-pin lands with the fact and keeps its route, so neither half reads as torn."""
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub)
    target = _target_graph(hub)

    assert _restart(hub, chunk_id, node="audit", to_graph=target).status_code == 202

    engine = create_engine_from_url(f"sqlite:///{tmp_path / 'hub.db'}")
    assert hub_invariants(engine).run() == []


def test_the_move_refuses_an_unknown_target_graph(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub)

    resp = _restart(hub, chunk_id, to_graph="gr_nope")

    assert resp.status_code == 404, resp.text
    assert _detail(hub, chunk_id)["latest_epoch"] == 1


def test_the_move_refuses_a_retired_target_graph(tmp_path: Path) -> None:
    """Retired is the operator's brake on new work reaching a graph, and this is new work."""
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub)
    target = _target_graph(hub)
    assert hub.client.post(f"/api/graphs/{target}/retire").status_code == 202

    resp = _restart(hub, chunk_id, node="audit", to_graph=target)

    assert resp.status_code == 409, resp.text
    detail = _detail(hub, chunk_id)
    assert (detail["latest_epoch"], detail["graph_id"] != target) == (1, True)


def test_the_move_refuses_a_target_the_chunk_is_already_on(tmp_path: Path) -> None:
    """A no-op re-pin — plain ``restart`` is the verb for moving within one graph."""
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub)
    pinned = _detail(hub, chunk_id)["graph_id"]

    resp = _restart(hub, chunk_id, node="build", to_graph=pinned)

    assert resp.status_code == 409, resp.text
    assert _detail(hub, chunk_id)["latest_epoch"] == 1


def test_the_move_refuses_a_node_the_target_graph_does_not_carry(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub)
    target = _target_graph(hub)

    resp = _restart(hub, chunk_id, node="plan", to_graph=target)

    assert resp.status_code == 409, resp.text
    assert "plan" in resp.json()["detail"]
    detail = _detail(hub, chunk_id)
    assert (detail["latest_epoch"], detail["graph_id"] == target) == (1, False)


def test_the_move_refuses_an_unnamed_node_whose_name_match_fails(tmp_path: Path) -> None:
    """Never a silent rewind to the target's entry: the chunk's position is real."""
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub)
    assert _restart(hub, chunk_id, node="plan").status_code == 202  # a real position the target lacks
    target = _target_graph(hub)

    resp = _restart(hub, chunk_id, to_graph=target)

    assert resp.status_code == 409, resp.text
    assert "plan" in resp.json()["detail"]
    detail = _detail(hub, chunk_id)
    assert (detail["latest_epoch"], detail["graph_id"] == target) == (2, False)


def test_a_restart_of_a_paused_chunk_is_suppressed_not_refused(tmp_path: Path) -> None:
    """Pause outranks the move: the restart is accepted and recorded, the chunk stays paused."""
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub)
    assert hub.client.post(f"/api/chunks/{chunk_id}/pause", json={"by": "ada"}).status_code == 202
    assert _detail(hub, chunk_id)["status"] == "paused"

    resp = _restart(hub, chunk_id)

    assert resp.status_code == 202, resp.text
    detail = _detail(hub, chunk_id)
    assert [move["epoch"] for move in detail["restarts"]] == [2]
    assert detail["latest_epoch"] == 2
    assert detail["status"] == "paused"


def test_a_cross_graph_restart_of_a_never_moved_chunk_records_the_re_pin(tmp_path: Path) -> None:
    """The re-pin is a migration row even when the chunk has never moved off its entry node."""
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub)
    source = _detail(hub, chunk_id)["graph_id"]
    assert _detail(hub, chunk_id)["history"] == []
    target = _target_graph(hub)

    assert _restart(hub, chunk_id, to_graph=target).status_code == 202

    detail = _detail(hub, chunk_id)
    assert len(detail["migrations"]) == 1
    migration = detail["migrations"][0]
    assert (migration["from_graph_id"], migration["to_graph_id"], migration["source"]) == (source, target, "restart")
    facts = hub.default_adapter(IReadChunkFactsRepository).load_facts(chunk_id)
    assert facts is not None
    assert facts.migrations[0].epoch == facts.restarts[0].epoch == 2


def test_every_re_entry_into_the_forced_visit_is_fresh(tmp_path: Path) -> None:
    """Every lease minted on the forced visit gets a fresh session."""
    hub = build_hub(tmp_path)
    chunk_id = _mint(hub)
    assert _restart(hub, chunk_id, node="build").status_code == 202

    for epoch in (2, 3, 4):
        node = hub.client.get(f"/api/fleet/chunks/{chunk_id}/envelope").json()["node"]
        assert node["node_name"] == "build"
        assert node["session"] == SessionMode.FRESH.value, f"re-entry at epoch {epoch} resumed"
        report_lease(hub, chunk_id, epoch=epoch, seq=epoch)

    facts = hub.default_adapter(IReadChunkFactsRepository).load_facts(chunk_id)
    assert facts is not None
    assert facts.entered_by_restart() is True
