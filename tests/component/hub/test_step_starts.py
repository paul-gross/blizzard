"""``step_starts`` through the hub's runner paths — component tier.

A runner's claim, its transition onto a runner's next step, and a restart onto one each write one live row naming
the node and what began the visit, judged for nobody yet; every write that moves the chunk off the node, releases its
route, or ends it closes the row in the same transaction. A replay or a runner's own requeue writes none,
and a gate writes none. The hub-step paths are in ``tests/component/hub/test_step_starts_hub_steps.py``."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import cast

import sqlalchemy as sa

from tests.support.chunk_units import chunk_unit
from tests.support.scaffolding import (
    HubHarness,
    build_hub,
    hub_scoped,
    hub_store_connections,
    ingest,
    report_escalation,
    report_lease,
)
from tests.support.step_start_rows import StartRow, newest_id, starts
from winter_fleet.hub.domain.chunk.ports.dependencies import (
    DEPENDENCIES_LOCK,
    FoldTarget,
    IReadChunkDependenciesRepository,
    IWriteChunkDependenciesRepository,
)
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository, IWriteChunkRecordRepository
from winter_fleet.hub.domain.chunk.ports.route import IReadChunkRouteRepository, IWriteChunkRouteRepository
from winter_fleet.hub.store import schema as s
from winter_fleet.tools.invariants import hub_invariants

_POINTER = {"source": "default", "ref": "21"}

_TRIAGE_YAML = """
name: triage
entry: triage
nodes:
  triage:
    executor: runner
    prompt: Triage it.
    judgement:
      prompt: Assess the triage.
      choices:
        pass:
          description: Triaged.
          to: done
"""

_YAML = """
name: default-delivery
entry: plan
nodes:
  plan:
    executor: runner
    prompt: Plan it.
    judgement:
      prompt: Assess the plan.
      choices:
        pass:
          description: Planned.
          to: build
  build:
    executor: runner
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
        review:
          description: Needs a person.
          to: signoff
  signoff:
    executor: runner
    judgement:
      by: human
      choices:
        approve:
          description: Approved.
          to: done
"""


def _claim_body(chunk_id: str, runner_id: str = "r1") -> dict[str, object]:
    return {"chunk_id": chunk_id, "runner_id": runner_id, "workspace_id": "w1", "environment_ids": ["env-a"]}


def _claimed(hub: HubHarness) -> tuple[str, str]:
    """A chunk on ``_YAML``'s graph ``r1`` claimed at ``plan``, leased at epoch 1; ``(chunk_id, plan_node_id)``."""
    assert hub.client.post("/api/graphs", json={"definition_yaml": _YAML}).status_code == 201
    chunk_id = ingest(hub, [_POINTER])
    claim = hub.client.post("/api/fleet/routes", json=_claim_body(chunk_id))
    assert claim.status_code == 201, claim.text
    report_lease(hub, chunk_id, epoch=1, seq=1)
    return chunk_id, claim.json()["envelope"]["node"]["node_id"]


def _tick(hub: HubHarness) -> None:
    """Move the hub's clock on, so each write lands at its own instant and rows order by ``started_at``."""
    hub.clock.advance(timedelta(seconds=1))


def _complete(hub: HubHarness, chunk_id: str, *, choice: str, from_node_id: str, epoch: int = 1) -> dict[str, object]:
    _tick(hub)
    resp = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/completions",
        json={"choice": choice, "epoch": epoch, "runner_id": "r1", "from_node_id": from_node_id, "artifacts": []},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _node_id(hub: HubHarness, chunk_id: str) -> str:
    resp = hub.client.get(f"/api/chunks/{chunk_id}")
    assert resp.status_code == 200, resp.text
    return resp.json()["current_node_id"]


def _route_id(hub: HubHarness, chunk_id: str) -> str:
    with hub.engine.connect() as conn:
        return conn.execute(
            hub_scoped(sa.select(s.route_created.c.route_id).where(s.route_created.c.chunk_id == chunk_id))
        ).scalar_one()


def _at_build(hub: HubHarness) -> tuple[str, str]:
    """A claimed chunk ``r1`` has moved from ``plan`` to ``build``; ``(chunk_id, build_node_id)``."""
    chunk_id, plan = _claimed(hub)
    _complete(hub, chunk_id, choice="pass", from_node_id=plan)
    return chunk_id, _node_id(hub, chunk_id)


def _assert_agrees(hub: HubHarness) -> None:
    assert [v for v in hub_invariants(hub.engine).run() if v.invariant == "hub:step-start-agrees"] == []


def test_a_claim_starts_the_visit_to_the_claimed_node(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)

    chunk_id, plan = _claimed(hub)

    assert starts(hub, chunk_id) == [StartRow(plan, f"claim:{_route_id(hub, chunk_id)}", None, live=True)]
    _assert_agrees(hub)


def test_a_replayed_claim_is_refused_before_the_claim_write(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, _plan = _claimed(hub)
    before = starts(hub, chunk_id)

    replay = hub.client.post("/api/fleet/routes", json=_claim_body(chunk_id))

    assert replay.status_code == 409, replay.text
    assert replay.json()["type"] == "urn:blizzard:problem:claim-conflict"
    assert starts(hub, chunk_id) == before


def test_a_second_claim_write_over_a_live_visit_starts_no_second_row(tmp_path: Path) -> None:
    """No public path reaches the claim write while a visit is live — admission refuses a held chunk — so this drives
    ``record_route`` through the store's adapter a second time, over the first claim's live row."""
    hub = build_hub(tmp_path)
    chunk_id, plan = _claimed(hub)
    before = starts(hub, chunk_id)
    route = hub.default_adapter(IReadChunkRouteRepository).route_of(chunk_id)
    assert route is not None

    _tick(hub)
    with chunk_unit(hub_store_connections(hub.engine), [chunk_id]) as tx:
        cast(IWriteChunkRouteRepository, hub.default_adapter(IReadChunkRouteRepository)).record_route(
            route, token_hash="th_second", at=hub.clock.now(), transaction=tx, step_node_id=plan
        )

    assert starts(hub, chunk_id) == before
    assert before[0].live


def test_a_transition_to_a_runners_next_step_ends_the_visit_and_starts_the_next(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, plan = _claimed(hub)

    _complete(hub, chunk_id, choice="pass", from_node_id=plan)

    build = _node_id(hub, chunk_id)
    first, second = starts(hub, chunk_id)
    assert first.node_id == plan
    assert not first.live
    assert second == StartRow(build, f"transition:{newest_id(hub, s.transitions, chunk_id)}", None, live=True)
    _assert_agrees(hub)


def test_a_replayed_completion_starts_no_second_visit(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, plan = _claimed(hub)
    _complete(hub, chunk_id, choice="pass", from_node_id=plan)
    before = starts(hub, chunk_id)

    _complete(hub, chunk_id, choice="pass", from_node_id=plan)

    assert starts(hub, chunk_id) == before


def test_a_retry_of_the_same_node_is_a_new_visit(tmp_path: Path) -> None:
    """A ``fail`` back onto ``build`` is a transition — the visit it ends and the one it starts are two."""
    hub = build_hub(tmp_path)
    chunk_id, build = _at_build(hub)

    _complete(hub, chunk_id, choice="fail", from_node_id=build)

    rows = starts(hub, chunk_id)
    assert [r.live for r in rows] == [False, False, True]
    assert rows[-1].node_id == build


def test_a_completion_to_done_ends_the_visit(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, build = _at_build(hub)

    _complete(hub, chunk_id, choice="pass", from_node_id=build)

    assert [r.live for r in starts(hub, chunk_id)] == [False, False]
    _assert_agrees(hub)


def test_a_transition_to_a_gate_ends_the_visit_and_starts_none(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, build = _at_build(hub)

    parked = _complete(hub, chunk_id, choice="review", from_node_id=build)

    assert parked["outcome"] == "parked_at_gate", parked
    assert [r.live for r in starts(hub, chunk_id)] == [False, False]
    _assert_agrees(hub)


def test_a_restart_onto_a_runner_step_ends_the_visit_and_starts_the_landed_one(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, plan = _claimed(hub)

    _tick(hub)
    assert hub.client.post(f"/api/chunks/{chunk_id}/restart", json={"node": "build"}).status_code == 202

    first, second = starts(hub, chunk_id)
    assert (first.node_id, first.live) == (plan, False)
    restart_id = newest_id(hub, s.chunk_restarts, chunk_id)
    assert second == StartRow(_node_id(hub, chunk_id), f"restart:{restart_id}", None, live=True)
    _assert_agrees(hub)


def test_a_cross_graph_restart_onto_a_runner_step_starts_the_landed_visit_on_the_new_graph(tmp_path: Path) -> None:
    """The landed node is the target graph's, so only that graph can say it is a runner's step."""
    hub = build_hub(tmp_path)
    chunk_id, plan = _claimed(hub)
    target = hub.client.post("/api/graphs", json={"definition_yaml": _YAML.replace("default-delivery", "other")})
    assert target.status_code == 201, target.text
    target_id = target.json()["graph_id"]

    _tick(hub)
    restarted = hub.client.post(f"/api/chunks/{chunk_id}/restart", json={"node": "build", "to_graph": target_id})
    assert restarted.status_code == 202, restarted.text

    detail = hub.client.get(f"/api/chunks/{chunk_id}").json()
    assert (detail["graph_id"], detail["current_node_name"]) == (target_id, "build")
    landed = _node_id(hub, chunk_id)
    first, second = starts(hub, chunk_id)
    assert (first.node_id, first.live) == (plan, False)
    assert landed != first.node_id
    assert second == StartRow(landed, f"restart:{newest_id(hub, s.chunk_restarts, chunk_id)}", None, live=True)
    _assert_agrees(hub)


def test_a_completion_whose_landing_migrates_ends_the_visit(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    assert hub.client.post("/api/graphs", json={"definition_yaml": _TRIAGE_YAML}).status_code == 201
    migrating = _YAML.replace("          to: signoff", "          to: graph:triage")
    assert hub.client.post("/api/graphs", json={"definition_yaml": migrating}).status_code == 201
    chunk_id = ingest(hub, [_POINTER])
    claim = hub.client.post("/api/fleet/routes", json=_claim_body(chunk_id))
    assert claim.status_code == 201, claim.text
    report_lease(hub, chunk_id, epoch=1, seq=1)
    plan = claim.json()["envelope"]["node"]["node_id"]
    _complete(hub, chunk_id, choice="pass", from_node_id=plan)
    build = _node_id(hub, chunk_id)

    migrated = _complete(hub, chunk_id, choice="review", from_node_id=build)

    assert migrated["outcome"] == "migrated", migrated
    assert [(r.node_id, r.live) for r in starts(hub, chunk_id)] == [(plan, False), (build, False)]
    _assert_agrees(hub)


def test_a_delete_ends_a_live_visit(tmp_path: Path) -> None:
    """The API refuses to delete a claimed chunk, and only a claimed chunk at a runner's step has a live row, so this
    drives the delete's store write through the adapter over the claim's live row."""
    hub = build_hub(tmp_path)
    chunk_id, plan = _claimed(hub)

    _tick(hub)
    with chunk_unit(hub_store_connections(hub.engine), [chunk_id]) as tx:
        cast(IWriteChunkRecordRepository, hub.default_adapter(IReadChunkRecordRepository)).record_deleted(
            chunk_id, by="operator", at=hub.clock.now(), transaction=tx
        )

    assert [(r.node_id, r.live) for r in starts(hub, chunk_id)] == [(plan, False)]
    _assert_agrees(hub)


def test_a_grouping_ends_a_live_visit(tmp_path: Path) -> None:
    """The API refuses to group a claimed chunk, and only a claimed chunk at a runner's step has a live row, so this
    drives the group fold's store write through the adapter over the claim's live row."""
    hub = build_hub(tmp_path)
    chunk_id, plan = _claimed(hub)
    into = ingest(hub, [{"source": "default", "ref": "22"}])

    _tick(hub)
    with chunk_unit(hub_store_connections(hub.engine), [chunk_id, into], [DEPENDENCIES_LOCK]) as tx:
        cast(IWriteChunkDependenciesRepository, hub.default_adapter(IReadChunkDependenciesRepository)).record_fold(
            [FoldTarget(chunk_id, release=[], mint=[])],
            grouped_into=into,
            by="operator",
            at=hub.clock.now(),
            transaction=tx,
        )

    assert [(r.node_id, r.live) for r in starts(hub, chunk_id)] == [(plan, False)]
    _assert_agrees(hub)


def test_a_restart_of_an_unheld_chunk_starts_none(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    assert hub.client.post("/api/graphs", json={"definition_yaml": _YAML}).status_code == 201
    chunk_id = ingest(hub, [_POINTER])

    hub.stand_at(chunk_id, "build")

    assert starts(hub, chunk_id) == []
    _assert_agrees(hub)


def test_a_stop_ends_the_visit(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, _plan = _claimed(hub)

    assert hub.client.post(f"/api/chunks/{chunk_id}/stop", json={"by": "operator"}).status_code == 202

    assert [r.live for r in starts(hub, chunk_id)] == [False]
    _assert_agrees(hub)


def test_a_detach_ends_the_visit_and_the_next_claim_starts_another(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, plan = _claimed(hub)

    assert hub.client.post(f"/api/chunks/{chunk_id}/detach").status_code == 202
    assert [r.live for r in starts(hub, chunk_id)] == [False]
    _assert_agrees(hub)

    _tick(hub)
    reclaim = hub.client.post("/api/fleet/routes", json=_claim_body(chunk_id, "r2"))
    assert reclaim.status_code == 201, reclaim.text
    rows = starts(hub, chunk_id)
    assert [r.live for r in rows] == [False, True]
    assert rows[-1].node_id == plan
    assert rows[-1].entered_by.startswith("claim:")
    _assert_agrees(hub)


def test_a_hub_requeue_ends_the_visit(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, _plan = _claimed(hub)
    assert report_escalation(hub, chunk_id, epoch=1, seq=2)["applied"] == [2]

    assert hub.client.post(f"/api/chunks/{chunk_id}/requeues").status_code == 202

    assert [r.live for r in starts(hub, chunk_id)] == [False]
    _assert_agrees(hub)


def test_a_runners_own_requeue_keeps_the_visit(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, _plan = _claimed(hub)
    assert report_escalation(hub, chunk_id, epoch=1, seq=2)["applied"] == [2]
    before = starts(hub, chunk_id)

    noted = hub.client.post(
        "/api/fleet/events",
        json={
            "runner_id": "r1",
            "facts": [
                {
                    "seq": 3,
                    "kind": "requeue.noted",
                    "payload": {"chunk_id": chunk_id, "note": "try again", "at": "2026-07-17T13:00:00+00:00"},
                }
            ],
        },
    )
    assert noted.status_code == 200, noted.text
    assert noted.json()["applied"] == [3]
    report_lease(hub, chunk_id, epoch=2, seq=4)

    assert starts(hub, chunk_id) == before
    assert before[0].live
    _assert_agrees(hub)


def test_an_operator_completion_ends_the_visit(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, _plan = _claimed(hub)

    assert hub.client.post(f"/api/chunks/{chunk_id}/complete", json={"by": "alice"}).status_code == 202

    assert [r.live for r in starts(hub, chunk_id)] == [False]
    _assert_agrees(hub)
