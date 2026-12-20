"""Registration, matched offer, locked claim and held recovery each check shell support."""

from pathlib import Path

from tests.support.hub_request_auth import ingest_chunk
from tests.support.scaffolding import build_hub, make_ready, report_lease
from winter_fleet.hub.domain.chunk.ports.route import IReadChunkRouteRepository
from winter_fleet.hub.store import schema as s

_SHELL = """
name: default-delivery
entry: verify
nodes:
  verify:
    executor: runner
    mode: shell
    checks: []
    judgement:
      choices:
        pass: {description: Checked, to: done}
        fail: {description: Failed, to: escalate}
"""


def test_registration_and_registry_flag_shell_gate_until_an_agent_shares_the_name(tmp_path: Path) -> None:
    client = build_hub(tmp_path).client
    minted = client.post("/api/graphs", json={"definition_yaml": _SHELL})
    assert minted.status_code == 201, minted.text

    def assert_flags(expected: list[dict[str, str]]) -> None:
        body = {"runner_id": "runner-a", "workspace_id": "w1", "shell_checks": True, "gates": ["verify"]}
        registered = client.post("/api/fleet/runners", json=body)
        assert registered.status_code == 201, registered.text
        assert registered.json()["unenforceable_gates"] == expected
        assert client.get("/api/runners/runner-a").json()["unenforceable_gates"] == expected
        assert client.get("/api/runners").json()["runners"][0]["unenforceable_gates"] == expected

    assert_flags([{"node": "verify", "reason": "shell-executed"}])
    agent = """
name: agent-review
entry: verify
nodes:
  verify:
    prompt: Verify
    judgement:
      prompt: Did the checks pass?
      choices:
        pass: {description: Checked, to: done}
        fail: {description: Failed, to: escalate}
"""
    minted = client.post("/api/graphs", json={"definition_yaml": agent})
    assert minted.status_code == 201, minted.text
    assert_flags([])


def test_withdrawal_before_claim_and_after_claim_preserves_held_work(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auto_register_claimants=False)
    client = hub.client
    minted = client.post("/api/graphs", json={"definition_yaml": _SHELL})
    assert minted.status_code == 201, minted.text
    chunk_id = ingest_chunk(hub)
    make_ready(hub, chunk_id)
    path = f"/api/fleet/chunks/{chunk_id}"
    peek = "/api/fleet/queue/peek"
    claim = {"chunk_id": chunk_id, "workspace_id": "w1", "environment_ids": ["held"]}
    opt = {"shell_checks": True}

    def register(*, enabled: bool) -> None:
        body = {"workspace_id": "w1", **(opt if enabled else {})}
        response = client.post("/api/fleet/runners", json=body)
        assert response.status_code == 201, response.text

    register(enabled=False)
    assert client.post(peek, json=opt).json()["entries"] == []
    assert client.get("/api/runners/r1/next-claim").json()["passed"][0]["chunk_id"] == chunk_id
    register(enabled=True)
    assert client.get(peek).json()["entries"] == []
    assert client.post(peek, json={}).json()["entries"] == []
    assert client.get("/api/runners/r1/next-claim").json()["next"]["chunk_id"] == chunk_id
    assert client.post(peek, json=opt).json()["entries"][0]["shell_node"] is True
    assert client.post("/api/fleet/routes", json=claim).status_code == 409
    register(enabled=False)
    refused = client.post("/api/fleet/routes", json={**claim, **opt})
    assert refused.status_code == 409
    assert refused.json()["type"] == "urn:blizzard:problem:claim-incompatible"
    register(enabled=True)
    won = client.post("/api/fleet/routes", json={**claim, **opt})
    assert won.status_code == 201, won.text
    assert won.json()["envelope"]["node"]["mode"] == "shell"
    route = hub.default_adapter(IReadChunkRouteRepository).route_of(chunk_id)
    assert route is not None and route.shell_checks
    register(enabled=False)
    assert client.get(f"{path}/envelope").status_code == 409
    assert client.post(f"{path}/route-token").status_code == 409
    assert client.post(f"{path}/route-token/recovery", params={"route_id": route.route_id}).status_code == 409
    assert hub.default_adapter(IReadChunkRouteRepository).route_of(chunk_id) == route
    register(enabled=True)
    assert client.get(f"{path}/envelope").json()["node"]["mode"] == "shell"
    assert client.post(f"{path}/route-token").status_code == 200
    # A newly capable runner cannot retrofit an old route's consent.
    with hub.engine.begin() as conn:
        conn.execute(
            s.route_created.update()
            .where(s.route_created.c.tenant_id == hub.tenant, s.route_created.c.route_id == route.route_id)
            .values(shell_checks=False)
        )
    assert client.get(f"{path}/envelope").status_code == 409
    assert client.post(f"{path}/route-token").status_code == 409


def test_quota_filter_skips_agent_head_but_checks_mixed_graph_successor(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    client = hub.client
    agent = ingest_chunk(hub)
    make_ready(hub, agent)
    graph = (
        _SHELL.replace("default-delivery", "mixed-review").replace("to: done", "to: review")
        + """
  review:
    executor: runner
    prompt: Review
    judgement:
      prompt: Ready?
      choices:
        pass: {description: Reviewed, to: done}
        fail: {description: Failed, to: escalate}
"""
    )
    minted = client.post("/api/graphs", json={"definition_yaml": graph})
    assert minted.status_code == 201, minted.text
    mixed = ingest_chunk(hub, pointer_token="default:2")
    # Pin the graph and queue order explicitly: the fixture clock gives both mints the same timestamp.
    pinned = client.patch(f"/api/chunks/{mixed}", json={"graph_id": minted.json()["graph_id"]})
    assert pinned.status_code == 202, pinned.text
    make_ready(hub, mixed)
    ordered = client.put("/api/queue", json={"chunk_ids": [agent, mixed]})
    assert ordered.status_code == 200, ordered.text
    snapshot = {"shell_checks": True, "capabilities": [{"harness_id": "claude", "default": True}]}
    assert client.post("/api/fleet/runners", json={**snapshot, "workspace_id": "w1"}).status_code == 201
    peek = "/api/fleet/queue/peek"
    assert client.post(peek, json=snapshot).json()["entries"][0]["chunk_id"] == agent
    filtered = {**snapshot, "shell_only": True}
    (entry,) = client.post(peek, json=filtered).json()["entries"]
    assert entry["chunk_id"] == mixed and entry["shell_node"] and entry["position"] == 1
    assert not client.post(peek, json={**filtered, "capabilities": []}).json()["entries"]
    assert not client.post(peek, json={**filtered, "shell_checks": False}).json()["entries"]


def test_downgraded_agent_cannot_receive_a_shell_successor(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auto_register_claimants=False)
    client = hub.client
    graph = (
        _SHELL.replace("entry: verify", "entry: build")
        + """
  build:
    executor: runner
    prompt: Build
    judgement:
      prompt: Ready?
      choices:
        pass: {description: Built, to: verify}
        fail: {description: Failed, to: escalate}
"""
    )
    minted = client.post("/api/graphs", json={"definition_yaml": graph})
    assert minted.status_code == 201, minted.text
    chunk_id = ingest_chunk(hub)
    make_ready(hub, chunk_id)
    registration = {"workspace_id": "w1", "capabilities": [{"harness_id": "claude", "default": True}]}
    assert client.post("/api/fleet/runners", json={**registration, "shell_checks": True}).status_code == 201
    claim = {"chunk_id": chunk_id, "workspace_id": "w1", "environment_ids": ["held"]}
    assert client.post("/api/fleet/routes", json=claim).status_code == 409
    won = client.post("/api/fleet/routes", json={**claim, "shell_checks": True})
    assert won.status_code == 201, won.text
    report_lease(hub, chunk_id, epoch=1, seq=1)
    assert client.post("/api/fleet/runners", json=registration).status_code == 201
    result = client.post(
        f"/api/fleet/chunks/{chunk_id}/completions",
        json={"choice": "pass", "epoch": 1, "from_node_id": won.json()["envelope"]["node"]["node_id"]},
    )
    assert result.status_code == 409, result.text
    assert "next_envelope" not in result.json()
    assert client.post("/api/fleet/runners", json={**registration, "shell_checks": True}).status_code == 201
    assert client.get(f"/api/fleet/chunks/{chunk_id}/envelope").json()["node"]["mode"] == "shell"


def test_legacy_claim_needs_no_opt_in(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = ingest_chunk(hub)
    make_ready(hub, chunk_id)
    won = hub.client.post(
        "/api/fleet/routes", json={"chunk_id": chunk_id, "workspace_id": "w1", "environment_ids": ["held"]}
    )
    assert won.status_code == 201, won.text
