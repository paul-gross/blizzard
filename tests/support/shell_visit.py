"""A claimed shell visit for completion and migrated concurrency tests."""

from __future__ import annotations

from typing import Any

from tests.support.scaffolding import SEEDED_CAPABILITIES, HubHarness, added_runner, ingest, seed_runner
from winter_fleet.foundation.check_report import Report
from winter_fleet.hub.domain.execution.fleet import FleetService

SHELL_GRAPH = """
name: default-delivery
entry: verify
nodes:
  verify:
    executor: runner
    mode: shell
    checks: []
    judgement:
      choices:
        pass: {description: Green., to: done}
        fail: {description: Retry., to: verify}
"""


def mint(hub: HubHarness, definition: str) -> str:
    response = hub.client.post("/api/graphs", json={"definition_yaml": definition})
    assert response.status_code == 201, response.text
    return response.json()["graph_id"]


class ShellVisit:
    def __init__(self, hub: HubHarness, definition: str = SHELL_GRAPH, *, shell_checks: bool = True) -> None:
        self.hub = hub
        self.graph_id = mint(hub, definition)
        self.chunk_id = ingest(hub, [{"source": "default", "ref": "1"}])
        seed_runner(hub, "r1", register=False)
        hub.default_adapter(FleetService).register(
            added_runner(hub, "r1"), "w1", capabilities=SEEDED_CAPABILITIES, shell_checks=True
        )
        claim = hub.client.post(
            "/api/fleet/routes",
            json={
                "chunk_id": self.chunk_id,
                "runner_id": "r1",
                "workspace_id": "w1",
                "environment_ids": ["e"],
                "shell_checks": shell_checks,
            },
        )
        assert claim.status_code == 201, claim.text
        self.node_id = claim.json()["envelope"]["node"]["node_id"]
        self.token = claim.json()["route_token"]
        self.lease(1)

    def lease(self, epoch: int) -> None:
        self.epoch = epoch
        self.lease_id = f"lease-{epoch}"
        payload = {
            "chunk_id": self.chunk_id,
            "route_token": self.token,
            "epoch": epoch,
            "lease_id": self.lease_id,
        }
        ack = self.hub.client.post(
            "/api/fleet/events",
            json={"runner_id": "r1", "facts": [{"seq": epoch, "kind": "lease.minted", "payload": payload}]},
        )
        assert ack.status_code == 200 and ack.json()["applied"] == [epoch], ack.text

    def complete(self, **changes: object) -> dict[str, Any]:
        artifact = {"name": "check-report", "kind": "asset", "content": Report.from_results([]).model_dump_json()}
        response = self.hub.client.post(
            f"/api/fleet/chunks/{self.chunk_id}/completions",
            json={
                "runner_id": "r1",
                "epoch": self.epoch,
                "lease_id": self.lease_id,
                "route_token": self.token,
                "from_node_id": self.node_id,
                "choice": "pass",
                "artifacts": [artifact],
                **changes,
            },
        )
        assert response.status_code == 200, response.text
        return response.json()
