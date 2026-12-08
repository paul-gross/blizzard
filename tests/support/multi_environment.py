"""Set up a reported multi-environment workspace for component claim tests."""

from tests.support.hub_request_auth import bearer
from tests.support.scaffolding import HubHarness


def admit_two_environments(hub: HubHarness, chunk_id: str) -> None:
    """Set demand two and bind the existing fixture runner to a host reporting that limit."""
    assert hub.client.patch(f"/api/chunks/{chunk_id}", json={"environments_wanted": 2}).status_code == 202
    registered = hub.client.post(
        "/api/fleet/runners",
        json={
            "runner_id": "r1",
            "workspace_id": "w1",
            "capabilities": [{"harness_id": "claude", "default": True}],
        },
    )
    assert registered.status_code == 201, registered.text
    host = hub.client.post("/api/hosts", json={"name": "multi-environment-host"}).json()
    assert hub.client.post(f"/api/hosts/{host['host_id']}/adoptions", json={"runner_ids": ["r1"]}).status_code == 200
    response = hub.client.post(
        "/api/fleet/host",
        json={"name": "multi-environment-host", "workspaces": [{"workspace_id": "w1", "claim_limit": 2}]},
        headers=bearer(host["token"]),
    )
    assert response.status_code == 200, response.text
    response = hub.client.post(
        "/api/fleet/runners",
        json={
            "runner_id": "r1",
            "workspace_id": "w1",
            "bindings": [{"project": "default", "workspace_id": "w1"}],
            "capabilities": [{"harness_id": "claude", "default": True}],
        },
    )
    assert response.status_code == 201, response.text
