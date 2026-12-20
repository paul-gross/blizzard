"""The packaged triage router drives real migrations.

Proves the packaged wiring: reconciling the shipped set mints every graph the default
graph's choices name, a default-pinned chunk claims at ``triage``, and each authored
choice routes to its promised lane/node.
"""

from __future__ import annotations

from pathlib import Path

import httpx2
import pytest

from tests.support.scaffolding import HubHarness, build_hub, pointer_token, report_lease
from winter_fleet.hub.documents import YAML_CODEC
from winter_fleet.hub.domain.graph.authoring import GraphMintService
from winter_fleet.hub.domain.graph.model import IReadGraphRepository
from winter_fleet.hub.graph_sync import GraphReconciliation, GraphSyncStatus
from winter_fleet.hub.graphs import PACKAGED


def _reconciled_hub(tmp_path: Path):
    """A hub with the whole packaged set minted, the way a deploy's reconcile does."""
    hub = build_hub(tmp_path)
    outcomes = GraphReconciliation(
        hub.default_adapter(GraphMintService), hub.default_adapter(IReadGraphRepository), YAML_CODEC, PACKAGED
    ).outcomes()
    assert {o.name for o in outcomes} >= {"default-delivery", "bas-dwf", "adv-dwf", "bas-hwf"}
    assert all(o.status is GraphSyncStatus.MINTED for o in outcomes), outcomes
    return hub


def _claimed_triage_chunk(hub: HubHarness, *, ref: str) -> tuple[str, str]:
    """Ingest + promote + claim one default-pinned chunk; returns (chunk_id, node_id)."""
    chunk_id = hub.client.post(
        "/api/chunks", json={"tokens": [pointer_token({"source": "default", "ref": ref})]}
    ).json()["chunk_id"]
    hub.client.post(f"/api/chunks/{chunk_id}/promote")
    envelope = hub.client.post(
        "/api/fleet/routes",
        json={"chunk_id": chunk_id, "runner_id": "r1", "workspace_id": "w1", "environment_ids": ["e"]},
    ).json()["envelope"]
    assert envelope["node"]["node_name"] == "triage"  # the front door is the entry node
    report_lease(hub, chunk_id, epoch=1, seq=1)
    return chunk_id, envelope["node"]["node_id"]


def _route(hub: HubHarness, chunk_id: str, node_id: str, choice: str) -> httpx2.Response:
    return hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/completions",
        json={
            "choice": choice,
            "epoch": 1,
            "runner_id": "r1",
            "from_node_id": node_id,
            "artifacts": [
                {"name": "triage-findings", "kind": "asset", "content": "routing rationale"},
                {"name": "branch", "kind": "asset", "content": "fix/some-slug"},
            ],
        },
    )


def test_reconciling_the_packaged_set_twice_is_idempotent(tmp_path: Path) -> None:
    hub = _reconciled_hub(tmp_path)
    again = GraphReconciliation(
        hub.default_adapter(GraphMintService), hub.default_adapter(IReadGraphRepository), YAML_CODEC, PACKAGED
    ).outcomes()
    assert all(o.status is GraphSyncStatus.UP_TO_DATE for o in again), again


def test_the_basic_choice_lands_the_chunk_at_bas_dwf_build(tmp_path: Path) -> None:
    hub = _reconciled_hub(tmp_path)
    chunk_id, node_id = _claimed_triage_chunk(hub, ref="1")

    resp = _route(hub, chunk_id, node_id, "basic")

    assert resp.status_code == 200, resp.text
    assert resp.json()["outcome"] == "migrated"
    detail = hub.client.get(f"/api/chunks/{chunk_id}").json()
    bas_dwf_id = next(g["graph_id"] for g in hub.client.get("/api/graphs").json() if g["name"] == "bas-dwf")
    assert detail["graph_id"] == bas_dwf_id
    assert detail["current_node_name"] == "build"  # entry landing — bas-dwf has no triage node
    assert detail["status"] == "ready"  # re-queued under the lane, claimable
    migration = detail["migrations"][0]
    artifact = next(a for a in detail["artifacts"] if a["name"] == "triage-findings")
    assert migration["source"] == "authored-edge"
    assert (migration["from_node_id"], migration["epoch"]) == (node_id, 1)
    assert (artifact["node_id"], artifact["epoch"], artifact["content"]) == (node_id, 1, "routing rationale")


def test_the_advanced_choice_lands_the_chunk_at_adv_dwf_plan(tmp_path: Path) -> None:
    hub = _reconciled_hub(tmp_path)
    chunk_id, node_id = _claimed_triage_chunk(hub, ref="2")

    resp = _route(hub, chunk_id, node_id, "advanced")

    assert resp.status_code == 200, resp.text
    assert resp.json()["outcome"] == "migrated"
    detail = hub.client.get(f"/api/chunks/{chunk_id}").json()
    adv_dwf_id = next(g["graph_id"] for g in hub.client.get("/api/graphs").json() if g["name"] == "adv-dwf")
    assert detail["graph_id"] == adv_dwf_id
    assert detail["current_node_name"] == "plan"  # entry landing — adv-dwf has no triage node
    assert detail["status"] == "ready"


def test_the_harness_choice_lands_the_chunk_at_bas_hwf_build(tmp_path: Path) -> None:
    hub = _reconciled_hub(tmp_path)
    chunk_id, node_id = _claimed_triage_chunk(hub, ref="4")

    resp = _route(hub, chunk_id, node_id, "harness")

    assert resp.status_code == 200, resp.text
    assert resp.json()["outcome"] == "migrated"
    detail = hub.client.get(f"/api/chunks/{chunk_id}").json()
    bas_hwf_id = next(g["graph_id"] for g in hub.client.get("/api/graphs").json() if g["name"] == "bas-hwf")
    assert detail["graph_id"] == bas_hwf_id
    assert detail["current_node_name"] == "build"  # entry landing — bas-hwf has no triage node
    assert detail["status"] == "ready"  # re-queued under the lane, claimable


def test_the_already_done_choice_closes_the_chunk_without_entering_a_lane(tmp_path: Path) -> None:
    hub = _reconciled_hub(tmp_path)
    chunk_id, node_id = _claimed_triage_chunk(hub, ref="3")

    resp = _route(hub, chunk_id, node_id, "already-done")

    assert resp.status_code == 200, resp.text
    detail = hub.client.get(f"/api/chunks/{chunk_id}").json()
    assert detail["status"] == "done"
    # The evidence outlives the chunk: the rationale asset is on the record, and no
    # commit artifact exists — nothing was built or delivered on the way out.
    kinds = {a["name"]: a["kind"] for a in detail["artifacts"]}
    assert kinds.get("triage-findings") == "asset"
    assert "git_commit" not in kinds.values()


@pytest.mark.parametrize(("choice", "node_name"), [("advanced", "plan"), ("basic", "build")])
def test_the_declared_branch_is_readable_from_the_landing_node_envelope(
    tmp_path: Path, choice: str, node_name: str
) -> None:
    hub = _reconciled_hub(tmp_path)
    chunk_id, node_id = _claimed_triage_chunk(hub, ref="5")
    assert _route(hub, chunk_id, node_id, choice).status_code == 200
    envelope = hub.client.post(
        "/api/fleet/routes",
        json={"chunk_id": chunk_id, "runner_id": "r1", "workspace_id": "w1", "environment_ids": ["e"]},
    ).json()["envelope"]
    assert envelope["node"]["node_name"] == node_name
    artifacts = hub.client.get(f"/api/fleet/chunks/{chunk_id}/envelope").json()["artifacts"]
    declared = [a for a in artifacts if a["name"] == "branch"]
    assert [(a["node_name"], a["content"]) for a in declared] == [("triage", "fix/some-slug")]
