"""Shell evidence is accepted exactly with its visit's movement or escalation."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import event

from tests.support.scaffolding import build_hub, chunk_rows
from tests.support.shell_visit import SHELL_GRAPH, ShellVisit, mint
from winter_fleet.foundation.check_report import Report, Result, Tail
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal.chunk_movement_store import ChunkMovementStore

_CROSS = SHELL_GRAPH.replace("to: done", "to: graph:target")
_AGENT_CROSS = _CROSS.replace("mode: shell\n    checks: []", "prompt: Build.").replace(
    "judgement:", "judgement:\n      prompt: Assess."
)
_TARGET = SHELL_GRAPH.replace("name: default", "name: target")
_HUB = """
name: target
entry: verify
nodes:
  verify:
    executor: hub
    action: pass
    judgement:
      choices:
        success: {description: Delivered., to: review}
        failure: {description: Retry., to: verify}
  review:
    executor: runner
    prompt: Review.
    judgement:
      prompt: Assess.
      choices:
        pass: {description: Approved., to: done}
"""
_ASSET = {"kind": "asset", "name": "check-report", "content": Report.from_results([]).model_dump_json()}


def test_terminal_replay(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, produces_mode="enforce")
    visit = ShellVisit(hub)
    first = visit.complete()
    assert first["outcome"] == "done"
    _register(visit, enabled=False)
    assert visit.complete() == first
    assert chunk_rows(hub, s.transitions, visit.chunk_id) == chunk_rows(hub, s.artifacts, visit.chunk_id) == 1


def _register(visit: ShellVisit, *, enabled: bool) -> None:
    response = visit.hub.client.post(
        "/api/fleet/runners", json={"runner_id": "r1", "workspace_id": "w1", "shell_checks": enabled}
    )
    assert response.status_code == 201, response.text


@pytest.mark.parametrize("withdrawn", ["registration", "route"])
def test_fresh_plan_and_completion_need_both_shell_opt_ins(tmp_path: Path, withdrawn: str) -> None:
    hub = build_hub(tmp_path)
    visit = ShellVisit(hub)
    path = f"/api/fleet/chunks/{visit.chunk_id}/check-plan"
    attempt = {
        "runner_id": "r1",
        "route_token": visit.token,
        "from_node_id": visit.node_id,
        "epoch": visit.epoch,
        "lease_id": visit.lease_id,
    }
    assert hub.client.post(path, json=attempt).status_code == 200
    if withdrawn == "registration":
        _register(visit, enabled=False)
    else:
        # Simulate a legacy acquisition whose winner never opted in.
        with hub.engine.begin() as conn:
            conn.execute(
                s.route_created.update()
                .where(s.route_created.c.tenant_id == hub.tenant, s.route_created.c.chunk_id == visit.chunk_id)
                .values(shell_checks=False)
            )
    denied = hub.client.post(path, json=attempt)
    assert denied.status_code == 409, denied.text
    submission = {**attempt, "choice": "pass", "artifacts": [_ASSET]}
    completion_path = f"/api/fleet/chunks/{visit.chunk_id}/completions"
    refused = hub.client.post(completion_path, json=submission)
    if withdrawn == "registration":
        assert refused.status_code == 409, refused.text
        assert denied.json()["type"] == refused.json()["type"] == "urn:blizzard:problem:claim-incompatible"
        stale = hub.client.post(path, json={**attempt, "lease_id": "other"})
        assert stale.json()["type"] == "urn:blizzard:problem:stale-check-attempt"
    else:
        assert denied.json()["type"] == "urn:blizzard:problem:stale-check-attempt"
        assert refused.json()["outcome"] == "failure"
    for table in (s.transitions, s.artifacts, s.route_released):
        assert chunk_rows(hub, table, visit.chunk_id) == 0
    if withdrawn == "registration":
        _register(visit, enabled=True)
        assert hub.client.post(path, json=attempt).status_code == 200
        assert hub.client.post(completion_path, json=submission).json()["outcome"] == "done"
        assert chunk_rows(hub, s.transitions, visit.chunk_id) == chunk_rows(hub, s.artifacts, visit.chunk_id) == 1


def test_agent_lease_cannot_read_or_complete_the_shell_it_entered(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    source = SHELL_GRAPH.replace("entry: verify", "entry: build").replace(
        "nodes:",
        """nodes:
  build:
    executor: runner
    prompt: Build.
    judgement:
      prompt: Assess.
      choices:
        pass: {description: Ready., to: verify}""",
    )
    visit = ShellVisit(hub, source)
    arrival = visit.complete(artifacts=[])
    assert arrival["outcome"] == "next"
    node_id = arrival["next_envelope"]["node"]["node_id"]

    def plan_status() -> int:
        return hub.client.post(
            f"/api/fleet/chunks/{visit.chunk_id}/check-plan",
            json={
                "runner_id": "r1",
                "route_token": visit.token,
                "from_node_id": node_id,
                "epoch": visit.epoch,
                "lease_id": visit.lease_id,
            },
        ).status_code

    assert plan_status() == 409
    assert visit.complete(from_node_id=node_id)["outcome"] == "failure"
    assert visit.complete(artifacts=[]) == arrival
    assert chunk_rows(hub, s.transitions, visit.chunk_id) == 1
    assert chunk_rows(hub, s.artifacts, visit.chunk_id) == 0
    visit.lease(2)
    assert plan_status() == 200
    assert visit.complete(from_node_id=node_id)["outcome"] == "done"
    assert visit.complete(from_node_id=node_id)["outcome"] == "done"
    assert chunk_rows(hub, s.transitions, visit.chunk_id) == 2
    assert chunk_rows(hub, s.artifacts, visit.chunk_id) == 1


def test_runner_gate_cannot_park_shell_or_publish_evidence(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    visit = ShellVisit(hub)
    response = hub.client.post(
        f"/api/fleet/chunks/{visit.chunk_id}/decisions",
        json={
            "runner_id": "r1",
            "route_token": visit.token,
            "from_node_id": visit.node_id,
            "epoch": visit.epoch,
            "lease_id": visit.lease_id,
            "artifacts": [dict(_ASSET, attached=True)],
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["outcome"] == "failure"
    assert "shell" in response.json()["detail"]
    assert chunk_rows(hub, s.decisions, visit.chunk_id) == chunk_rows(hub, s.artifacts, visit.chunk_id) == 0
    assert visit.complete()["outcome"] == "done"


def test_refuse_invalid_evidence_and_claimants_in_warn_mode(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    visit = ShellVisit(hub)
    invalid: tuple[dict[str, object], ...] = (
        {"artifacts": []},
        {"artifacts": [_ASSET, _ASSET]},
        {"artifacts": [dict(_ASSET, attached=True)]},
        {"artifacts": [dict(_ASSET, name="other")]},
        {"artifacts": [dict(_ASSET, content="{")]},
        {"artifacts": [dict(_ASSET, content=_ASSET["content"].replace("No checks run", "OK"))]},
        {"decision_id": "decision"},
        {"check_results": [{"command": "true", "passed": True}]},
        {"choice": "fail"},
        {"lease_id": None},
        {"lease_id": "stale"},
        {"epoch": 2},
        {"runner_id": "r2"},
        {"route_token": None},
        {"route_token": "stale"},
    )
    for changes in invalid:
        assert visit.complete(**changes)["outcome"] == "failure", changes
    assert chunk_rows(hub, s.artifacts, visit.chunk_id) == chunk_rows(hub, s.transitions, visit.chunk_id) == 0


@pytest.mark.parametrize("method", ["missing", "authored", "auto", "forced", "latest"])
def test_unsafe_migration_parks_once_and_keeps_route_and_intent(tmp_path: Path, method: str) -> None:
    hub = build_hub(tmp_path, follow_latest=method == "latest")
    looping = SHELL_GRAPH.replace("to: done", "to: verify").replace("Retry., to: verify", "Retry., to: done")
    visit = ShellVisit(hub, _CROSS if method in ("missing", "authored") else looping)
    if method == "latest":
        hub.clock.advance(timedelta(minutes=1))
        mint(hub, SHELL_GRAPH)
    elif method != "missing":
        target = mint(hub, _TARGET)
        if method in ("auto", "forced"):
            intent = {"to_graph": target}
            if method == "forced":
                intent["node"] = "verify"
            patched = hub.client.patch(f"/api/chunks/{visit.chunk_id}", json={"intended_migration": intent})
            assert patched.status_code == 202, patched.text
    assert visit.complete(route_token=None)["outcome"] == "failure"
    first = visit.complete()
    assert first["outcome"] == "parked_at_gate", first
    if method == "missing":
        mint(hub, _HUB)
    assert visit.complete() == first
    with hub.engine.begin() as conn:
        conn.execute(
            s.escalations.update()
            .where(s.escalations.c.tenant_id == hub.tenant, s.escalations.c.chunk_id == visit.chunk_id)
            .values(detail="Earlier wording")
        )
    assert visit.complete() == {**first, "detail": "Earlier wording"}
    detail = hub.client.get(f"/api/chunks/{visit.chunk_id}").json()
    assert detail["graph_id"] == visit.graph_id
    assert (detail["intended_migration"] is not None) == (method in ("auto", "forced"))
    assert chunk_rows(hub, s.escalations, visit.chunk_id) == chunk_rows(hub, s.artifacts, visit.chunk_id) == 1
    for table in (s.chunk_migrations, s.transitions, s.route_released):
        assert chunk_rows(hub, table, visit.chunk_id) == 0


def test_replay_after_retained_route_migration(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    visit = ShellVisit(hub, _CROSS)
    mint(hub, _HUB)
    assert visit.complete()["outcome"] == visit.complete()["outcome"] == "hub_node_taken"
    assert chunk_rows(hub, s.chunk_migrations, visit.chunk_id) == chunk_rows(hub, s.artifacts, visit.chunk_id) == 1
    assert chunk_rows(hub, s.route_released, visit.chunk_id) == 0


@pytest.mark.parametrize("holder", ["legacy", "downgraded", "compatible"])
def test_agent_migration_to_hub_before_shell_checks_the_retained_holder(tmp_path: Path, holder: str) -> None:
    hub = build_hub(tmp_path)
    visit = ShellVisit(hub, _AGENT_CROSS, shell_checks=holder != "legacy")
    if holder == "downgraded":
        _register(visit, enabled=False)
    target = _HUB.replace("prompt: Review.", "mode: shell\n    checks: []").replace("      prompt: Assess.\n", "")
    target += "        fail: {description: Retry., to: review}\n"
    target_id = mint(hub, target)
    first = visit.complete(artifacts=[])
    assert visit.complete(artifacts=[])["outcome"] == first["outcome"]
    detail = hub.client.get(f"/api/chunks/{visit.chunk_id}").json()
    assert chunk_rows(hub, s.route_released, visit.chunk_id) == 0
    if holder == "compatible":
        assert first["outcome"] == "hub_node_taken"
        assert detail["graph_id"] == target_id
    else:
        assert first["outcome"] == "parked_at_gate"
        assert detail["escalation"]["cause"] == "shell-handoff-refused"
        assert detail["graph_id"] == visit.graph_id
        assert chunk_rows(hub, s.escalations, visit.chunk_id) == 1
        assert chunk_rows(hub, s.chunk_migrations, visit.chunk_id) == 0


def test_agent_to_shell_migration_keeps_the_workspace(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    visit = ShellVisit(hub, _AGENT_CROSS)
    mint(hub, _TARGET)
    first = visit.complete(artifacts=[])
    assert first["outcome"] == "parked_at_gate" and "handoff" in first["detail"]
    assert visit.complete(artifacts=[]) == first
    assert chunk_rows(hub, s.escalations, visit.chunk_id) == 1
    assert chunk_rows(hub, s.route_released, visit.chunk_id) == 0


def test_rekey_after_optimistic_read_prevents_escalation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = build_hub(tmp_path)
    visit = ShellVisit(hub, _CROSS)
    probe = ChunkMovementStore.accepted_transition_target

    def rekey(store: ChunkMovementStore, chunk_id: str, *, from_node_id: str, epoch: int) -> str | None:
        result = probe(store, chunk_id, from_node_id=from_node_id, epoch=epoch)
        response = hub.client.post(f"/api/fleet/chunks/{chunk_id}/route-token", json={"runner_id": "r1"})
        assert response.status_code == 200, response.text
        return result

    monkeypatch.setattr(ChunkMovementStore, "accepted_transition_target", rekey)
    assert visit.complete()["outcome"] == "failure"
    assert chunk_rows(hub, s.escalations, visit.chunk_id) == chunk_rows(hub, s.artifacts, visit.chunk_id) == 0


def _failed_report() -> str:
    silent = Tail(text="", truncated=False)
    failed = Result(
        repository_id=None,
        repository_name=None,
        repository_slug=None,
        slug="test",
        passed=False,
        timed_out=False,
        exit_code=1,
        stdout=silent,
        stderr=silent,
    )
    return Report.from_results([failed]).model_dump_json()


def test_delayed_shell_replay_carries_the_accepted_visit_report(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    graph = SHELL_GRAPH.replace("to: done", "to: review").replace("to: verify", "to: review")
    graph += """
  review:
    executor: runner
    prompt: Review.
    judgement:
      prompt: Assess.
      choices:
        again: {description: Retry., to: verify}
        finish: {description: Approved., to: done}
"""
    visit = ShellVisit(hub, graph)
    failed = dict(_ASSET, content=_failed_report())
    first = visit.complete(choice="fail", artifacts=[failed])
    reader = first["next_envelope"]
    assert reader["artifacts"][0]["content"] == failed["content"]
    visit.lease(2)
    again = visit.complete(from_node_id=reader["node"]["node_id"], choice="again", artifacts=[])
    assert again["next_envelope"]["node"]["node_id"] == visit.node_id
    visit.lease(3)
    latest = visit.complete()["next_envelope"]
    assert latest["artifacts"][0]["epoch"] == 3
    assert latest["artifacts"][0]["content"] == _ASSET["content"]
    replay = visit.complete(epoch=1, lease_id="lease-1", choice="fail", artifacts=[failed])
    assert replay == first
    assert "artifact get check-report --node verify --epoch 1 --content" in reader["prompt"]
    assert chunk_rows(hub, s.artifacts, visit.chunk_id) == 2


def test_revisit_appends_a_distinct_report(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    visit = ShellVisit(hub)
    content = _failed_report()
    assert visit.complete(choice="fail", artifacts=[dict(_ASSET, content=content)])["outcome"] == "next"
    visit.lease(2)
    assert visit.complete()["outcome"] == "done"
    with hub.engine.connect() as conn:
        columns = s.artifacts.c
        versions = conn.execute(
            sa.select(columns.epoch, columns.data)
            .where(columns.tenant_id == hub.tenant, columns.chunk_id == visit.chunk_id)
            .order_by(columns.epoch)
        ).all()
    assert versions == [(1, content), (2, _ASSET["content"])]


def test_publication_failure_rolls_back_both_rows(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    visit = ShellVisit(hub)

    @event.listens_for(hub.engine, "after_cursor_execute")
    def fail_publication(_conn: object, _cursor: object, statement: str, *_args: object) -> None:
        if "INSERT INTO artifacts" in statement:
            raise RuntimeError("publication failed")

    with pytest.raises(RuntimeError, match="publication failed"):
        visit.complete()
    assert chunk_rows(hub, s.artifacts, visit.chunk_id) == chunk_rows(hub, s.transitions, visit.chunk_id) == 0
