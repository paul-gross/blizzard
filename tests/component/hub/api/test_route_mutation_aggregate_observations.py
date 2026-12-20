"""Aggregate runtime refusals for route release and token rotation."""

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
from tests.support.scaffolding import build_hub, close_tenant, ingest, report_lease, seed_runner
from tests.support.shell_claim import incompatible_holder
from tests.support.store_free_process import store_free
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.hub.api.auth import RunnerAuth
from winter_fleet.hub.api.auth_session import AdmittedTenant, resolve_tenant
from winter_fleet.hub.domain.execution.claim import ClaimService, RekeyDeniedTerminal
from winter_fleet.hub.open_tenants import OpenTenants
from winter_fleet.wire.auth import (
    AuthenticationRequiredProblem,
    AuthenticationRevokedProblem,
    AuthenticationUnresolvedProblem,
)
from winter_fleet.wire.chunk import ChunkNotFoundProblem
from winter_fleet.wire.problem import HubStoreUnavailableProblem
from winter_fleet.wire.release import ReleaseProblem
from winter_fleet.wire.route import (
    RouteClaimIncompatibleProblem,
    RouteNotFoundProblem,
    RouteNotHeldProblem,
    RouteTerminalProblem,
)
from winter_fleet.wire.runner import RunnerRetiredProblem
from winter_fleet.wire.tenant import TenantCredentialMismatchProblem, TenantNotFoundProblem


@pytest.mark.parametrize("suffix", ["release", "route-token", "route-token/recovery"])
def test_route_mutation_problem_variants_are_aggregated(
    tmp_path: Path, suffix: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = build_hub(tmp_path)
    holder = seed_runner(hub, "holder")
    other = seed_runner(hub, "other")
    _, revoked, retired = seed_credential_runners(hub)
    if suffix != "release":
        graph = """name: default-delivery
entry: build
nodes:
  build:
    executor: runner
    prompt: Build.
    judgement:
      prompt: Assess.
      choices:
        pass:
          description: Complete.
          to: done
"""
        assert hub.client.post("/api/graphs", json={"definition_yaml": graph}).status_code == 201
    chunk = ingest(hub, [{"source": "default", "ref": "mutation"}])
    claim = hub.client.post(
        "/api/fleet/routes",
        json={"chunk_id": chunk, "runner_id": "holder", "workspace_id": "w1", "environment_ids": ["env-1"]},
    )
    assert claim.status_code == 201, claim.text
    path = f"/api/fleet/chunks/{{chunk_id}}/{suffix}"
    url = path.replace("{chunk_id}", chunk)
    if suffix == "route-token/recovery":
        route_id = hub.client.get("/api/fleet/chunk-statuses", params={"chunk_id": [chunk]}).json()[0]["route_id"]
        url += "?route_id=" + route_id
    body = (
        {"runner_id": "holder", "epoch": 0, "reason": "throttled", "route_token": claim.json()["route_token"]}
        if suffix == "release"
        else {}
    )
    observations: list[RefusalObservation] = []

    def observe(response: Response, status: int, model: type[BaseModel]) -> None:
        observe_refusal(observations, response, "post", path, status, model)

    assert hub.app is not None
    client = TestClient(hub.app)
    observe(client.post(url, json=body), 401, AuthenticationRequiredProblem)
    observe(client.post(url, json=body, headers=bearer("invalid")), 401, AuthenticationUnresolvedProblem)
    observe(client.post(url, json=body, headers=bearer(revoked)), 401, AuthenticationRevokedProblem)
    observe(client.post(url, json=body, headers=bearer(retired)), 403, RunnerRetiredProblem)
    observe(client.post(url, json=body, headers=bearer(other)), 403, RouteNotHeldProblem)
    missing = path.replace("{chunk_id}", "ch_missing")
    if suffix == "route-token/recovery":
        missing += "?route_id=missing"
    observe(
        client.post(missing, json=body, headers=bearer(holder)),
        404,
        ChunkNotFoundProblem if suffix == "release" else RouteNotFoundProblem,
    )
    if suffix == "release":
        observe(client.post(url, json=body, headers=bearer(holder)), 409, ReleaseProblem)
    elif suffix == "route-token":
        done_chunk = ingest(hub, [{"source": "default", "ref": "done"}])
        done_claim = hub.client.post(
            "/api/fleet/routes",
            json={"chunk_id": done_chunk, "runner_id": "holder", "workspace_id": "w1", "environment_ids": ["env-1"]},
        )
        assert done_claim.status_code == 201, done_claim.text
        node = hub.client.get(f"/api/chunks/{done_chunk}").json()["current_node_id"]
        report_lease(hub, done_chunk, epoch=1, seq=1, runner_id="holder")
        done = hub.client.post(
            f"/api/fleet/chunks/{done_chunk}/completions",
            json={"choice": "pass", "epoch": 1, "runner_id": "holder", "from_node_id": node, "artifacts": []},
        )
        assert done.status_code == 200 and done.json()["outcome"] == "done", done.text
        done_url = path.replace("{chunk_id}", done_chunk)
        observe(client.post(done_url, headers=bearer(holder)), 409, RouteTerminalProblem)
    else:

        def refuse_terminal(*args: object, **kwargs: object) -> str:
            raise RekeyDeniedTerminal(chunk_id=chunk, status=ChunkStatus.DONE)

        with monkeypatch.context() as patch:
            patch.setattr(hub.default_adapter(ClaimService), "rekey", refuse_terminal)
            observe(client.post(url, headers=bearer(holder)), 409, RouteTerminalProblem)
    if suffix != "release":
        observe(incompatible_holder(tmp_path, suffix), 409, RouteClaimIncompatibleProblem)
    tenant = hub.add_tenant("other-tenant")
    observe(
        client.post(url, json=body, headers={**bearer(holder), "X-Blizzard-Tenant": tenant.tenant}),
        400,
        TenantCredentialMismatchProblem,
    )
    with store_free(hub.app):
        observe(client.post(url, json=body, headers=bearer(holder)), 503, HubStoreUnavailableProblem)

    def close_before_resolution(request: Request) -> AdmittedTenant:
        principal = RunnerAuth.of(request, machine_for(hub.process)).demand()
        close_tenant(hub.engine, principal.tenant_id)
        hub.resolve_hub(OpenTenants).refresh()
        return admission_for(request, hub.process)

    hub.app.dependency_overrides[resolve_tenant] = close_before_resolution
    observe(client.post(url, json=body, headers=bearer(holder)), 404, TenantNotFoundProblem)
    assert coverage_mismatches(hub.app.openapi(), {("post", path)}, observations) == []


@pytest.mark.parametrize("suffix", ["release-incomplete-binding", "release-throttled"])
def test_fenced_release_problem_variants_are_aggregated(tmp_path: Path, suffix: str) -> None:
    hub = build_hub(tmp_path)
    holder = seed_runner(hub, "holder")
    seed_runner(hub, "other")
    _, revoked, retired = seed_credential_runners(hub)
    chunk = ingest(hub, [{"source": "default", "ref": "fenced-release"}])
    claim = hub.client.post(
        "/api/fleet/routes",
        json={"chunk_id": chunk, "runner_id": "holder", "workspace_id": "w1", "environment_ids": ["env-1"]},
    )
    assert claim.status_code == 201, claim.text
    status = hub.client.get("/api/fleet/chunk-statuses", params={"chunk_id": [chunk]}).json()[0]
    path = f"/api/fleet/chunks/{{chunk_id}}/{suffix}"
    url = path.replace("{chunk_id}", chunk)
    body = {
        "runner_id": "holder",
        "epoch": 0,
        "route_id": status["route_id"],
        "route_token": claim.json()["route_token"],
        "workspace_id": "w1",
        "environment_ids": ["env-1"],
        "local_environment_ids": [],
        "local_workspace_ids": [],
    }
    observations: list[RefusalObservation] = []
    observe_refusal(
        observations, hub.client.post(url, json={**body, "runner_id": "other"}), "post", path, 403, RouteNotHeldProblem
    )
    observe_refusal(
        observations,
        hub.client.post(path.replace("{chunk_id}", "ch_missing"), json=body),
        "post",
        path,
        404,
        ChunkNotFoundProblem,
    )
    observe_refusal(observations, hub.client.post(url, json=body), "post", path, 409, ReleaseProblem)
    assert hub.client.get(f"/api/chunks/{chunk}").json()["status"] == "running"
    assert hub.app is not None
    client = TestClient(hub.app)
    tenant = hub.add_tenant("other-tenant")
    for headers, status, model in (
        ({}, 401, AuthenticationRequiredProblem),
        (bearer("invalid"), 401, AuthenticationUnresolvedProblem),
        (bearer(revoked), 401, AuthenticationRevokedProblem),
        (bearer(retired), 403, RunnerRetiredProblem),
        ({**bearer(holder), "X-Blizzard-Tenant": tenant.tenant}, 400, TenantCredentialMismatchProblem),
    ):
        observe_refusal(observations, client.post(url, json=body, headers=headers), "post", path, status, model)
    with store_free(hub.app):
        observe_refusal(
            observations,
            client.post(url, json=body, headers=bearer(holder)),
            "post",
            path,
            503,
            HubStoreUnavailableProblem,
        )

    def close_before_resolution(request: Request) -> AdmittedTenant:
        principal = RunnerAuth.of(request, machine_for(hub.process)).demand()
        close_tenant(hub.engine, principal.tenant_id)
        hub.resolve_hub(OpenTenants).refresh()
        return admission_for(request, hub.process)

    hub.app.dependency_overrides[resolve_tenant] = close_before_resolution
    observe_refusal(
        observations, client.post(url, json=body, headers=bearer(holder)), "post", path, 404, TenantNotFoundProblem
    )
    assert coverage_mismatches(hub.app.openapi(), {("post", path)}, observations) == []
