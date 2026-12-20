"""Aggregate problem responses on runner chunk execution mutations."""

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
from tests.support.shell_claim import claim_shell, incompatible_holder
from tests.support.store_free_process import store_free
from winter_fleet.hub.api.auth import RunnerAuth
from winter_fleet.hub.api.auth_session import AdmittedTenant, resolve_tenant
from winter_fleet.hub.domain.config.check_definitions import CheckConfigurationError, IReadCheckRepository
from winter_fleet.hub.domain.graph.model import IReadGraphRepository
from winter_fleet.hub.open_tenants import OpenTenants
from winter_fleet.wire.auth import (
    AuthenticationRequiredProblem,
    AuthenticationRevokedProblem,
    AuthenticationUnresolvedProblem,
)
from winter_fleet.wire.chunk import ChunkNotFoundProblem, StaleCheckAttemptProblem, UnreadableCheckConfigProblem
from winter_fleet.wire.problem import HubStoreUnavailableProblem
from winter_fleet.wire.route import PinnedGraphMissingProblem, RouteClaimIncompatibleProblem, RouteNotHeldProblem
from winter_fleet.wire.runner import RunnerRetiredProblem
from winter_fleet.wire.tenant import TenantCredentialMismatchProblem, TenantNotFoundProblem


@pytest.mark.parametrize("suffix", ["hub-advance", "completions", "decisions", "check-plan"])
def test_chunk_mutation_problem_variants_are_aggregated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, suffix: str
) -> None:
    hub = build_hub(tmp_path)
    assert hub.app is not None
    client = TestClient(hub.app)
    live, revoked, retired = seed_credential_runners(hub)
    path = f"/api/fleet/chunks/{{chunk_id}}/{suffix}"
    url = path.format(chunk_id="ch_missing")
    body: dict[str, object] = {"from_node_id": "node", "epoch": 1, "choice": "pass"}
    if suffix == "check-plan":
        chunk, body = claim_shell(hub)
    else:
        chunk = hub.client.post("/api/chunks", json={"tokens": ["default:1"]}).json()["chunk_id"]
    other = hub.add_tenant("other")
    observations: list[RefusalObservation] = []

    def observe(response: Response, status: int, model: type[BaseModel]) -> None:
        observe_refusal(observations, response, "post", path, status, model)

    for headers, status, model in (
        ({}, 401, AuthenticationRequiredProblem),
        (bearer("invalid"), 401, AuthenticationUnresolvedProblem),
        (bearer(revoked), 401, AuthenticationRevokedProblem),
        (bearer(retired), 403, RunnerRetiredProblem),
        ({**bearer(live), "X-Blizzard-Tenant": other.tenant}, 400, TenantCredentialMismatchProblem),
        (bearer(live), 404, ChunkNotFoundProblem),
    ):
        observe(client.post(url, json=body, headers=headers), status, model)

    def missing_graph(_graph_id: str) -> None:
        return None

    target = path.format(chunk_id=chunk)
    if suffix == "check-plan":
        observe(client.post(target, json=body, headers=bearer(live)), 403, RouteNotHeldProblem)
        observe(hub.client.post(target, json=body), 409, StaleCheckAttemptProblem)
        fact = {"seq": 1, "kind": "lease.minted", "payload": {**body, "chunk_id": chunk}}
        ack = hub.client.post("/api/fleet/events", json={"facts": [fact]})
        assert ack.json()["applied"] == [1], ack.text

        def unreadable(*args: object, **kwargs: object) -> None:
            raise CheckConfigurationError("private configuration")

        with monkeypatch.context() as patch:
            patch.setattr(hub.default_adapter(IReadCheckRepository), "for_project", unreadable)
            failed = hub.client.post(target, json=body)
            observe(failed, 500, UnreadableCheckConfigProblem)
            assert "private configuration" not in failed.text
        downgraded = hub.client.post("/api/fleet/runners", json={"workspace_id": "w1", "shell_checks": False})
        assert downgraded.status_code == 201, downgraded.text
        observe(hub.client.post(target, json=body), 409, RouteClaimIncompatibleProblem)
    else:
        with monkeypatch.context() as patch:
            patch.setattr(hub.default_adapter(IReadGraphRepository), "get", missing_graph)
            observe(client.post(target, json=body, headers=bearer(live)), 500, PinnedGraphMissingProblem)
    if suffix == "completions":
        observe(incompatible_holder(tmp_path, suffix), 409, RouteClaimIncompatibleProblem)

    with store_free(hub.app):
        observe(client.post(url, json=body, headers=bearer(live)), 503, HubStoreUnavailableProblem)

    def close_before_resolution(request: Request) -> AdmittedTenant:
        principal = RunnerAuth.of(request, machine_for(hub.process)).demand()
        close_tenant(hub.engine, principal.tenant_id)
        hub.resolve_hub(OpenTenants).refresh()
        return admission_for(request, hub.process)

    hub.app.dependency_overrides[resolve_tenant] = close_before_resolution
    observe(client.post(url, json=body, headers=bearer(live)), 404, TenantNotFoundProblem)
    assert coverage_mismatches(hub.app.openapi(), {("post", path)}, observations) == []
