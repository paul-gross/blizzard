"""``hub:step-start-agrees`` over a real hub store: a chunk the hub drove holds it, and each way a ``step_starts`` row
can disagree with the chunk's route and position — a held route with no live row, a live row on an ended chunk, one
at another node, one at a runner's node with no route — is a violation naming the chunk."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import sqlalchemy as sa

from tests.support.hub_command_graphs import ALWAYS_PENDING_GRAPH_YAML
from tests.support.scaffolding import HubHarness, build_hub, hub_scoped, ingest, report_lease
from winter_fleet.hub.store import schema as s
from winter_fleet.tools.invariants import hub_invariants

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
"""


def _claimed(hub: HubHarness) -> str:
    assert hub.client.post("/api/graphs", json={"definition_yaml": _YAML}).status_code == 201
    chunk_id = ingest(hub, [{"source": "default", "ref": "7"}])
    claim = hub.client.post(
        "/api/fleet/routes",
        json={"chunk_id": chunk_id, "runner_id": "r1", "workspace_id": "w1", "environment_ids": ["env-a"]},
    )
    assert claim.status_code == 201, claim.text
    report_lease(hub, chunk_id, epoch=1, seq=1)
    return chunk_id


def _moved_to_build(hub: HubHarness, chunk_id: str) -> None:
    hub.clock.advance(timedelta(seconds=1))
    plan = hub.client.get(f"/api/chunks/{chunk_id}").json()["current_node_id"]
    resp = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/completions",
        json={"choice": "pass", "epoch": 1, "runner_id": "r1", "from_node_id": plan, "artifacts": []},
    )
    assert resp.status_code == 200, resp.text


def _tamper(hub: HubHarness, chunk_id: str, **values: object) -> None:
    """Overwrite ``chunk_id``'s newest ``step_starts`` row with ``values``."""
    t = s.step_starts
    with hub.engine.begin() as conn:
        newest = conn.execute(
            hub_scoped(
                sa.select(t.c.start_id)
                .where(t.c.chunk_id == chunk_id)
                .order_by(t.c.started_at.desc(), t.c.start_id.desc())
                .limit(1)
            )
        ).scalar_one()
        conn.execute(sa.update(t).where(t.c.tenant_id == hub.tenant, t.c.start_id == newest).values(**values))


def _details(hub: HubHarness) -> list[str]:
    return [v.detail for v in hub_invariants(hub.engine).run() if v.invariant == "hub:step-start-agrees"]


def test_a_claimed_then_advanced_chunk_holds_it(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _claimed(hub)
    _moved_to_build(hub, chunk_id)

    assert _details(hub) == []


def test_a_held_route_with_no_live_start_is_a_violation(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _claimed(hub)
    _tamper(hub, chunk_id, ended_at=hub.clock.now())

    (detail,) = _details(hub)
    assert chunk_id in detail
    assert "holds a route claimed at its node but no live step start" in detail


def test_a_route_claimed_before_the_newest_movement_owes_no_live_start(tmp_path: Path) -> None:
    """A transition with no successor start — a hub step's, before its first turn — leaves the claim behind it."""
    hub = build_hub(tmp_path)
    chunk_id = _claimed(hub)
    _moved_to_build(hub, chunk_id)
    _tamper(hub, chunk_id, ended_at=hub.clock.now())

    assert _details(hub) == []


def test_a_live_start_on_an_ended_chunk_is_a_violation(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _claimed(hub)
    assert hub.client.post(f"/api/chunks/{chunk_id}/stop", json={"by": "operator"}).status_code == 202
    _tamper(hub, chunk_id, ended_at=None)

    (detail,) = _details(hub)
    assert chunk_id in detail
    assert "has ended" in detail


def test_a_live_start_at_another_node_is_a_violation(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _claimed(hub)
    _moved_to_build(hub, chunk_id)
    _tamper(hub, chunk_id, node_id="nd_elsewhere")

    (detail,) = _details(hub)
    assert chunk_id in detail
    assert "its live step start is at nd_elsewhere" in detail


def test_a_live_runner_start_with_no_route_is_a_violation(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _claimed(hub)
    _moved_to_build(hub, chunk_id)
    assert hub.client.post(f"/api/chunks/{chunk_id}/detach").status_code == 202
    _tamper(hub, chunk_id, ended_at=None)

    (detail,) = _details(hub)
    assert chunk_id in detail
    assert "holds no route" in detail


_GATE_ENTRY = """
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
"""

_HUB_ENTRY = ALWAYS_PENDING_GRAPH_YAML.replace("entry: build", "entry: merge")


def _claimed_on(hub: HubHarness, definition: str) -> str:
    assert hub.client.post("/api/graphs", json={"definition_yaml": definition}).status_code == 201
    chunk_id = ingest(hub, [{"source": "default", "ref": "9"}])
    claim = hub.client.post(
        "/api/fleet/routes",
        json={"chunk_id": chunk_id, "runner_id": "r1", "workspace_id": "w1", "environment_ids": ["env-a"]},
    )
    assert claim.status_code == 201, claim.text
    return chunk_id


def _rows(hub: HubHarness, chunk_id: str) -> list[object]:
    with hub.engine.connect() as conn:
        return list(conn.execute(hub_scoped(sa.select(s.step_starts).where(s.step_starts.c.chunk_id == chunk_id))))


def test_a_claim_at_a_gate_entry_starts_no_visit_and_owes_none(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _claimed_on(hub, _GATE_ENTRY)

    assert _rows(hub, chunk_id) == []
    assert _details(hub) == []


def test_a_claim_at_a_hub_step_entry_starts_no_visit_and_owes_none(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _claimed_on(hub, _HUB_ENTRY)

    assert _rows(hub, chunk_id) == []
    assert _details(hub) == []
