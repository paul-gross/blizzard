"""Claim response compatibility against bodies shipped in v0.5.0.

The expected dictionaries are captured from v0.5.0's claim problem constructors and
wire models, not constructed with this checkout's problem DTOs.
"""

from pathlib import Path
from typing import Literal, cast

import pytest
from httpx2 import Response
from pydantic import BaseModel, ConfigDict, ValidationError

from tests.support.hub_request_auth import bearer
from tests.support.scaffolding import build_hub, ingest, seed_runner
from winter_fleet.hub.domain.chunk.dependencies import DependencyService, PrerequisiteScope
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.runners.registration import IReadRunnerRegistry, IWriteRunnerRegistry
from winter_fleet.hub.domain.runners.version_window import VersionWindow


class ReleasedClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: str
    title: str
    detail: str
    instance: str
    chunk_id: str


class ReleasedStatus(ReleasedClaim):
    status: str


class ReleasedConflict(ReleasedClaim):
    held_by_runner_id: str


class ReleasedDependency(ReleasedClaim):
    prerequisite_chunk_id: str


class ReleasedIncompatible(ReleasedClaim):
    incompatible_runner_id: str
    reason: Literal["capability", "project", "binding", "targets"]


class ReleasedRunnerDenial(ReleasedClaim):
    status: int
    runner_id: str


def test_v05_claim_refusals_keep_the_released_bodies(tmp_path: Path) -> None:
    hub = build_hub(
        tmp_path, auto_register_claimants=False, hub_version="0.6", version_window=VersionWindow(floor="0.5")
    )
    tokens: dict[str, str] = {}
    for runner in ("old", "holder", "unserved", "modern", "modern-unserved", "retired", "too-old", "rescuer"):
        token = seed_runner(
            hub, runner, register=False, projects=() if runner in ("unserved", "modern-unserved") else None
        )
        tokens[runner] = token
        response = hub.client.post(
            "/api/fleet/runners",
            json={
                "runner_id": runner,
                "workspace_id": "w1",
                "version": "0.6.0" if runner.startswith("modern") else "0.5.0",
                "capabilities": [{"harness_id": "claude", "default": True}],
            },
            headers=bearer(token),
        )
        assert response.status_code == 201, response.text
    path = "/api/fleet/routes"

    def claim(runner: str, chunk: str, environment_ids: list[str] | None = None) -> Response:
        return hub.client.post(
            path,
            json={
                "runner_id": "forged",
                "chunk_id": chunk,
                "workspace_id": "w1",
                "environment_ids": ["env-1"] if environment_ids is None else environment_ids,
            },
            headers=bearer(tokens[runner]),
        )

    def check(response: Response, kind: str, title: str, detail: str, **fields: object) -> None:
        assert response.status_code == 409, response.text
        assert response.headers["content-type"] == "application/problem+json"
        models = {
            "not-ready": ReleasedStatus,
            "terminal": ReleasedStatus,
            "conflict": ReleasedConflict,
            "dependency": ReleasedDependency,
            "incompatible": ReleasedIncompatible,
        }
        models[kind].model_validate(response.json())
        assert response.json() == {
            "type": f"urn:blizzard:problem:claim-{kind}",
            "title": title,
            "detail": detail,
            "instance": path,
            **fields,
        }

    chunk = hub.client.post("/api/chunks", json={"tokens": ["default:1"]}).json()["chunk_id"]
    response = claim("old", chunk)
    check(
        response,
        "not-ready",
        "Claim denied: chunk not ready",
        f"chunk {chunk} is not_ready, not ready to claim",
        chunk_id=chunk,
        status="not_ready",
    )
    assert claim("modern", chunk).json()["status"] == 409
    assert hub.client.post(f"/api/chunks/{chunk}/promote").status_code == 202
    assert claim("holder", chunk).status_code == 201
    check(
        claim("old", chunk),
        "conflict",
        "Claim conflict",
        "chunk already claimed",
        chunk_id=chunk,
        held_by_runner_id="holder",
    )

    assert claim("modern", chunk).json()["status"] == 409

    terminal = ingest(hub, [{"source": "default", "ref": "terminal"}])
    assert hub.client.post(f"/api/chunks/{terminal}/stop", json={"by": "operator"}).status_code == 202
    check(
        claim("old", terminal),
        "terminal",
        "Claim denied: terminal chunk",
        "chunk is terminal",
        chunk_id=terminal,
        status="stopped",
    )
    assert claim("modern", terminal).json()["status"] == 409
    dependent = ingest(hub, [{"source": "default", "ref": "dependent"}])
    prerequisite = ingest(hub, [{"source": "default", "ref": "prerequisite"}])
    record = hub.default_adapter(IReadChunkRecordRepository).get(dependent)
    assert record is not None
    hub.default_adapter(DependencyService).declare(record, PrerequisiteScope(prerequisite), by="user:alice")
    check(
        claim("old", dependent),
        "dependency",
        "Claim denied: unmet prerequisite",
        "chunk depends on an unmet prerequisite",
        chunk_id=dependent,
        prerequisite_chunk_id=prerequisite,
    )
    assert claim("modern", dependent).json()["status"] == 409
    incompatible = ingest(hub, [{"source": "default", "ref": "incompatible"}])
    check(
        claim("unserved", incompatible),
        "incompatible",
        "Claim denied: incompatible runner",
        "runner does not serve the chunk's project default",
        chunk_id=incompatible,
        incompatible_runner_id="unserved",
        reason="project",
    )
    assert claim("modern-unserved", incompatible).json()["status"] == 409
    # Both denied claimants left the ready chunk available to an eligible runner.
    assert claim("rescuer", incompatible).status_code == 201
    invalid_environment = ingest(hub, [{"source": "default", "ref": "invalid-environment"}])
    old_environment = claim("old", invalid_environment, [])
    assert old_environment.status_code == 409
    released = ReleasedIncompatible.model_validate(old_environment.json())
    assert released.reason == "capability"
    assert hub.client.get(f"/api/chunks/{invalid_environment}").json()["route"] is None
    modern_environment = claim("modern", invalid_environment, [])
    assert modern_environment.status_code == 409
    assert modern_environment.json()["reason"] == "environment"
    with pytest.raises(ValidationError):
        ReleasedIncompatible.model_validate({**old_environment.json(), "reason": "environment"})
    assert hub.client.get(f"/api/chunks/{invalid_environment}").json()["route"] is None
    assert hub.client.post("/api/runners/old/pause", json={"by": "operator"}).status_code == 200
    paused = claim("old", dependent)
    assert paused.status_code == 403
    assert paused.json() == {
        "type": "urn:blizzard:problem:claim-paused",
        "title": "Claim denied: paused runner",
        "detail": "runner is paused at the hub",
        "instance": path,
        "status": 403,
        "chunk_id": dependent,
        "runner_id": "old",
    }
    assert hub.client.post("/api/runners/modern/pause", json={"by": "operator"}).status_code == 200
    modern_paused = claim("modern", dependent)
    assert modern_paused.status_code == 403
    assert "runner_id" not in modern_paused.json()

    registry = cast(IWriteRunnerRegistry, hub.default_adapter(IReadRunnerRegistry))
    registry.record_lifecycle("retired", retired=True, at=hub.clock.now(), by="operator", expected_lifecycle=0)
    retired = claim("retired", dependent)
    assert retired.status_code == 403
    assert ReleasedRunnerDenial.model_validate(retired.json()).model_dump() == {
        "type": "urn:blizzard:problem:claim-runner-retired",
        "title": "Claim denied: retired runner",
        "detail": "runner retired is retired — claim refused; `reinstate` it first",
        "instance": path,
        "status": 403,
        "chunk_id": dependent,
        "runner_id": "retired",
    }

    refused = hub.client.post(
        "/api/fleet/runners",
        headers=bearer(tokens["too-old"]),
        json={"workspace_id": "w1", "version": "0.4.0", "capabilities": [{"harness_id": "claude", "default": True}]},
    )
    assert refused.status_code == 409
    version_denial = claim("too-old", dependent)
    assert version_denial.status_code == 403
    assert ReleasedRunnerDenial.model_validate(version_denial.json()).model_dump() == {
        "type": "urn:blizzard:problem:claim-runner-version-refused",
        "title": "Claim denied: runner version refused",
        "detail": "runner too-old reporting version 0.4.0 is refused by the hub's window: too-old",
        "instance": path,
        "status": 403,
        "chunk_id": dependent,
        "runner_id": "too-old",
    }

    other = hub.add_tenant("other")
    other_token = seed_runner(other, "other-runner", register=False)
    registered = other.client.post(
        "/api/fleet/runners",
        headers=bearer(other_token),
        json={"workspace_id": "w1", "version": "0.5.0", "capabilities": [{"harness_id": "claude", "default": True}]},
    )
    assert registered.status_code == 201
    created = other.client.post("/api/work-sources/hub/items", json={"title": "other item", "body": "body"})
    assert created.status_code == 201, created.text
    other_chunk = created.json()["chunk_id"]
    other_denial = other.client.post(
        path,
        headers=bearer(other_token),
        json={"runner_id": "modern", "chunk_id": other_chunk, "workspace_id": "w1", "environment_ids": ["env-1"]},
    )
    assert other_denial.status_code == 409
    assert other_denial.json()["status"] == "not_ready"
    other_modern_token = seed_runner(other, "other-modern", register=False)
    registered_modern = other.client.post(
        "/api/fleet/runners",
        headers=bearer(other_modern_token),
        json={"workspace_id": "w1", "version": "0.6.0", "capabilities": [{"harness_id": "claude", "default": True}]},
    )
    assert registered_modern.status_code == 201
    other_modern_denial = other.client.post(
        path,
        headers=bearer(other_modern_token),
        json={"runner_id": "old", "chunk_id": other_chunk, "workspace_id": "w1", "environment_ids": ["env-1"]},
    )
    assert other_modern_denial.status_code == 409
    assert other_modern_denial.json()["status"] == 409
    assert other.client.post(f"/api/chunks/{other_chunk}/promote").status_code == 202
    assert (
        other.client.post(
            path,
            headers=bearer(other_modern_token),
            json={"chunk_id": other_chunk, "workspace_id": "w1", "environment_ids": ["env-1"]},
        ).status_code
        == 201
    )
    mismatch = hub.client.post(
        path,
        headers={**bearer(tokens["modern"]), "X-Blizzard-Tenant": other.tenant},
        json={"chunk_id": dependent, "workspace_id": "w1", "environment_ids": ["env-1"]},
    )
    assert mismatch.status_code == 400
