"""Aggregate real problem responses on fleet artifacts and events."""

from pathlib import Path

import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from httpx2 import Response
from pydantic import BaseModel

from blizzard.hub.api.auth import RunnerAuth
from blizzard.hub.api.auth_session import AdmittedTenant, resolve_tenant
from blizzard.hub.open_tenants import OpenTenants
from blizzard.wire.auth import (
    AuthenticationRequiredProblem,
    AuthenticationRevokedProblem,
    AuthenticationUnresolvedProblem,
)
from blizzard.wire.chunk import ChunkNotFoundProblem
from blizzard.wire.problem import HubStoreUnavailableProblem
from blizzard.wire.runner import RunnerRetiredProblem
from blizzard.wire.system_artifact import SystemArtifactNotFoundProblem
from blizzard.wire.tenant import TenantCredentialMismatchProblem, TenantNotFoundProblem
from tests.support.credential_runners import seed_credential_runners
from tests.support.direct_auth import admission_for, machine_for
from tests.support.hub_request_auth import bearer
from tests.support.refusal_observation import RefusalObservation, coverage_mismatches, observe_refusal
from tests.support.scaffolding import build_hub, close_tenant
from tests.support.store_free_process import store_free


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/api/fleet/system-artifacts"),
        ("get", "/api/fleet/system-artifacts/{name}"),
        ("post", "/api/fleet/events"),
    ],
)
def test_fleet_artifacts_and_events_refusals(tmp_path: Path, method: str, path: str) -> None:
    hub = build_hub(tmp_path)
    assert hub.app is not None
    client = TestClient(hub.app)
    live, revoked, retired = seed_credential_runners(hub)
    other = hub.add_tenant("other")
    url = path.format(name="missing/ghost")
    observations: list[RefusalObservation] = []

    def observe(response: Response, status: int, model: type[BaseModel]) -> None:
        observe_refusal(observations, response, method, path, status, model)

    def request(headers: dict[str, str]) -> Response:
        return client.request(method, url, headers=headers, json={"facts": []})

    for headers, status, model in (
        ({}, 401, AuthenticationRequiredProblem),
        (bearer("invalid"), 401, AuthenticationUnresolvedProblem),
        (bearer(revoked), 401, AuthenticationRevokedProblem),
        (bearer(retired), 403, RunnerRetiredProblem),
        ({**bearer(live), "X-Blizzard-Tenant": other.tenant}, 400, TenantCredentialMismatchProblem),
    ):
        observe(request(headers), status, model)

    if path.endswith("{name}"):
        observe(request(bearer(live)), 404, SystemArtifactNotFoundProblem)

    with store_free(hub.app):
        observe(request(bearer(live)), 503, HubStoreUnavailableProblem)

    def close_before_resolution(request: Request) -> AdmittedTenant:
        principal = RunnerAuth.of(request, machine_for(hub.process)).demand()
        close_tenant(hub.engine, principal.tenant_id)
        hub.resolve_hub(OpenTenants).refresh()
        return admission_for(request, hub.process)

    hub.app.dependency_overrides[resolve_tenant] = close_before_resolution
    observe(request(bearer(live)), 404, TenantNotFoundProblem)
    assert coverage_mismatches(hub.app.openapi(), {(method, path)}, observations) == []


def test_chunk_artifacts_not_found_refusal(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    assert hub.app is not None
    live, _, _ = seed_credential_runners(hub)
    path = "/api/fleet/chunks/{chunk_id}/artifacts"
    response = TestClient(hub.app).get(path.format(chunk_id="ch_missing"), headers=bearer(live))
    observations: list[RefusalObservation] = []
    observe_refusal(observations, response, "get", path, 404, ChunkNotFoundProblem)
    assert coverage_mismatches(hub.app.openapi(), {("get", path)}, observations) == []
