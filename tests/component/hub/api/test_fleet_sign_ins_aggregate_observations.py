"""Aggregate problem responses on the sign-in confirmation, which either machine credential reaches."""

from pathlib import Path

from fastapi import Request
from fastapi.testclient import TestClient
from httpx2 import Response
from pydantic import BaseModel

from tests.support.credential_runners import seed_credential_runners
from tests.support.direct_auth import admission_for, machine_for
from tests.support.hub_request_auth import bearer
from tests.support.refusal_observation import RefusalObservation, coverage_mismatches, observe_refusal
from tests.support.scaffolding import build_hub, close_tenant, hub_store_connections
from winter_fleet.foundation.tokens import TokenHash
from winter_fleet.hub.api.auth import RunnerAuth
from winter_fleet.hub.api.auth_session import AdmittedTenant, resolve_tenant
from winter_fleet.hub.domain.runners.host import HostTokenRotation
from winter_fleet.hub.open_tenants import OpenTenants
from winter_fleet.hub.store.internal.host_registry_store import HostRegistryStore
from winter_fleet.wire.auth import (
    AuthenticationRequiredProblem,
    AuthenticationRevokedProblem,
    AuthenticationUnresolvedProblem,
)
from winter_fleet.wire.host import HostRetiredProblem
from winter_fleet.wire.runner import RunnerRetiredProblem
from winter_fleet.wire.sign_in import SignInEndedProblem
from winter_fleet.wire.tenant import TenantCredentialMismatchProblem, TenantNotFoundProblem


def test_sign_in_confirmation_problem_variants_are_aggregated(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    assert hub.app is not None
    client = TestClient(hub.app)
    path = "/api/fleet/sign-ins/confirm"
    body = {"user_id": "usr_nobody"}
    live, revoked, retired = seed_credential_runners(hub)
    host = hub.client.post("/api/hosts", json={"name": "retired"})
    assert host.status_code == 201, host.text
    host_id = host.json()["host_id"]
    assert hub.client.post(f"/api/hosts/{host_id}/retire", json={}).status_code == 200
    # An enrollment that raced the retirement: its token still names the retired host.
    HostRegistryStore(hub_store_connections(hub.engine)).rotate_token(
        HostTokenRotation(host_id, TokenHash("raced").hex, hub.clock.now(), "racer")
    )
    other = hub.add_tenant("other")
    observations: list[RefusalObservation] = []

    def observe(response: Response, status: int, model: type[BaseModel]) -> None:
        observe_refusal(observations, response, "post", path, status, model)

    for headers, status, model in (
        ({}, 401, AuthenticationRequiredProblem),
        (bearer("unknown"), 401, AuthenticationUnresolvedProblem),
        (bearer(revoked), 401, AuthenticationRevokedProblem),
        (bearer(retired), 403, RunnerRetiredProblem),
        (bearer("raced"), 403, HostRetiredProblem),
        ({**bearer(live), "X-Winter-Tenant": other.tenant}, 400, TenantCredentialMismatchProblem),
        (bearer(live), 403, SignInEndedProblem),
    ):
        observe(client.post(path, json=body, headers=headers), status, model)

    def close_before_resolution(request: Request) -> AdmittedTenant:
        principal = RunnerAuth.of(request, machine_for(hub.process)).demand()
        close_tenant(hub.engine, principal.tenant_id)
        hub.resolve_hub(OpenTenants).refresh()
        return admission_for(request, hub.process)

    hub.app.dependency_overrides[resolve_tenant] = close_before_resolution
    observe(client.post(path, json=body, headers=bearer(live)), 404, TenantNotFoundProblem)
    assert coverage_mismatches(hub.app.openapi(), {("post", path)}, observations) == []
