"""Aggregate the observed fleet pause and resume problem responses."""

from pathlib import Path

import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from httpx2 import Response
from pydantic import BaseModel

from tests.support.credential_runners import seed_credential_runners
from tests.support.direct_auth import admission_for, machine_for
from tests.support.hub_request_auth import bearer
from tests.support.refusal_observation import RefusalObservation, coverage_mismatches, observe_refusal
from tests.support.scaffolding import build_hub, close_tenant
from tests.support.store_free_process import store_free
from winter_fleet.hub.api.auth import RunnerAuth
from winter_fleet.hub.api.auth_session import AdmittedTenant, resolve_tenant
from winter_fleet.hub.open_tenants import OpenTenants
from winter_fleet.wire.auth import (
    AuthenticationRequiredProblem,
    AuthenticationRevokedProblem,
    AuthenticationUnresolvedProblem,
)
from winter_fleet.wire.chunk import ChunkNotFoundProblem, ChunkNotPausableProblem
from winter_fleet.wire.problem import HubStoreUnavailableProblem
from winter_fleet.wire.runner import RunnerRetiredProblem
from winter_fleet.wire.tenant import TenantCredentialMismatchProblem, TenantNotFoundProblem


@pytest.mark.parametrize("operation", ["pause", "resume"])
def test_fleet_pause_and_resume_problem_variants(tmp_path: Path, operation: str) -> None:
    hub = build_hub(tmp_path)
    live, revoked, retired = seed_credential_runners(hub)
    created = hub.client.post("/api/chunks", json={"tokens": ["default:pause-observation"]})
    assert created.status_code == 201, created.text
    chunk = created.json()["chunk_id"]
    assert hub.client.post(f"/api/chunks/{chunk}/stop", json={"by": "operator"}).status_code == 202

    path = f"/api/fleet/chunks/{{chunk_id}}/{operation}"
    url = path.replace("{chunk_id}", chunk)
    observations: list[RefusalObservation] = []

    def observe(response: Response, status: int, model: type[BaseModel]) -> None:
        observe_refusal(observations, response, "post", path, status, model)

    assert hub.app is not None
    client = TestClient(hub.app)
    observe(client.post(url), 401, AuthenticationRequiredProblem)
    observe(client.post(url, headers=bearer("invalid")), 401, AuthenticationUnresolvedProblem)
    observe(client.post(url, headers=bearer(revoked)), 401, AuthenticationRevokedProblem)
    observe(client.post(url, headers=bearer(retired)), 403, RunnerRetiredProblem)
    observe(client.post(path.replace("{chunk_id}", "ch_missing"), headers=bearer(live)), 404, ChunkNotFoundProblem)
    if operation == "pause":
        observe(client.post(url, headers=bearer(live)), 409, ChunkNotPausableProblem)

    other = hub.add_tenant("other")
    observe(
        client.post(url, headers={**bearer(live), "X-Blizzard-Tenant": other.tenant}),
        400,
        TenantCredentialMismatchProblem,
    )
    with store_free(hub.app):
        observe(client.post(url, headers=bearer(live)), 503, HubStoreUnavailableProblem)

    def close_before_resolution(request: Request) -> AdmittedTenant:
        principal = RunnerAuth.of(request, machine_for(hub.process)).demand()
        close_tenant(hub.engine, principal.tenant_id)
        hub.resolve_hub(OpenTenants).refresh()
        return admission_for(request, hub.process)

    hub.app.dependency_overrides[resolve_tenant] = close_before_resolution
    observe(client.post(url, headers=bearer(live)), 404, TenantNotFoundProblem)
    assert coverage_mismatches(hub.app.openapi(), {("post", path)}, observations) == []
