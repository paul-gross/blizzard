"""Scripted shell visits on the mock fleet's control plane."""

from typing import Any

import httpx2


def seed_shell(hub: httpx2.Client, *, landing: str = "done") -> str:
    response = hub.post(
        "/_seed/chunk",
        json={
            "graph_id": "gr_shell",
            "entry": "verify",
            "nodes": {
                "verify": {
                    "mode": "shell",
                    "checks": ["test", "missing", "build", "test"],
                    "workspace_checks": {
                        "build": {"command": "make build", "timeout_seconds": 90},
                        "test": {"command": "make test", "timeout_seconds": 15},
                    },
                    "checks_timeout": 42,
                    "choices": [{"name": "pass", "to": landing}, {"name": "fail", "to": "verify"}],
                }
            },
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["chunk_id"]


def drive(runner: httpx2.Client, verb: str, **body: object) -> dict[str, Any]:
    response = runner.post(f"/_drive/{verb}", json=body)
    assert response.status_code == 200, response.text
    return response.json()
