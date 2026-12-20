"""Aggregate real problem responses on fleet artifacts and events."""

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
from winter_fleet.wire.chunk import ChunkNotFoundProblem
from winter_fleet.wire.problem import HubStoreUnavailableProblem
from winter_fleet.wire.runner import RunnerRetiredProblem
from winter_fleet.wire.system_artifact import SystemArtifactNotFoundProblem
from winter_fleet.wire.tenant import TenantCredentialMismatchProblem, TenantNotFoundProblem


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/api/fleet/system-artifacts"),
        ("get", "/api/fleet/system-artifacts/{name}"),
        ("get", "/api/fleet/chunks/{chunk_id}/artifacts"),
        ("post", "/api/fleet/events"),
    ],
)
def test_fleet_artifacts_and_events_refusals(tmp_path: Path, method: str, path: str) -> None:
    hub = build_hub(tmp_path)
    assert hub.app is not None
    client = TestClient(hub.app)
    live, revoked, retired = seed_credential_runners(hub)
    other = hub.add_tenant("other")
    url = path.format(name="missing/ghost", chunk_id="ch_missing")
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
    if path.endswith("/artifacts"):
        observe(request(bearer(live)), 404, ChunkNotFoundProblem)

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
