"""Exercise shell refusals with a real held route and a current registration."""

from pathlib import Path

from httpx2 import Response

from tests.support.scaffolding import HubHarness, build_hub, ingest, report_lease

_GRAPH = """
name: default-delivery
entry: verify
nodes:
  verify:
    executor: runner
    mode: shell
    checks: [{slug: build, timeout: 45}, test, build]
    judgement:
      choices:
        pass: {description: Green., to: done}
        fail: {description: Red., to: verify}
"""


def claim_shell(hub: HubHarness, *, agent_entry: bool = False) -> tuple[str, dict[str, object]]:
    definition = _GRAPH
    if agent_entry:
        definition = (
            _GRAPH.replace("entry: verify", "entry: build")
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
    graph = hub.client.post("/api/graphs", json={"definition_yaml": definition})
    assert graph.status_code == 201, graph.text
    chunk_id = ingest(hub, [{"source": "default", "ref": "shell-refusals"}])
    runner = {"workspace_id": "w1", "shell_checks": True}
    registration: dict[str, object] = dict(runner)
    if agent_entry:
        registration["capabilities"] = [{"harness_id": "claude", "default": True}]
    registered = hub.client.post("/api/fleet/runners", json=registration)
    assert registered.is_success, registered.text
    claim = hub.client.post("/api/fleet/routes", json={**runner, "chunk_id": chunk_id, "environment_ids": ["env-1"]})
    assert claim.status_code == 201, claim.text
    route = claim.json()
    return chunk_id, {
        "route_token": route["route_token"],
        "from_node_id": route["envelope"]["node"]["node_id"],
        "epoch": route["envelope"]["epoch"] + 1,
        "lease_id": "lease_first",
    }


def incompatible_holder(tmp_path: Path, suffix: str) -> Response:
    """Withdraw shell support while holding a shell node or completing its predecessor."""
    root = tmp_path / "shell"
    root.mkdir()
    hub = build_hub(root, auto_register_claimants=False)
    chunk, attempt = claim_shell(hub, agent_entry=suffix == "completions")
    if suffix == "completions":
        report_lease(hub, chunk, epoch=1, seq=1)
    registered = hub.client.post(
        "/api/fleet/runners", json={"workspace_id": "w1", "capabilities": [{"harness_id": "claude", "default": True}]}
    )
    assert registered.status_code == 201, registered.text
    url = f"/api/fleet/chunks/{chunk}/{suffix}"
    if suffix == "completions":
        return hub.client.post(url, json={"choice": "pass", "epoch": 1, "from_node_id": attempt["from_node_id"]})
    if suffix == "envelope":
        return hub.client.get(url)
    if suffix == "route-token/recovery":
        route_id = hub.client.get("/api/fleet/chunk-statuses", params={"chunk_id": [chunk]}).json()[0]["route_id"]
        return hub.client.post(url, params={"route_id": route_id})
    assert suffix == "route-token"
    return hub.client.post(url)
