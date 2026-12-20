"""Aggregate real problem responses for runner chunk reads."""

from datetime import UTC, datetime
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
from tests.support.scaffolding import (
    build_hub,
    close_tenant,
    default_project,
    default_tenant,
    hub_store_connections,
    seed_scope,
    seed_work_item,
)
from tests.support.shell_claim import incompatible_holder
from tests.support.store_free_process import store_free
from winter_fleet.hub.api.auth import RunnerAuth
from winter_fleet.hub.api.auth_session import AdmittedTenant, resolve_tenant
from winter_fleet.hub.domain.chunk.model import WorkItemAuthor
from winter_fleet.hub.domain.garden.run_context import RunContext
from winter_fleet.hub.domain.graph.model import IReadGraphRepository
from winter_fleet.hub.open_tenants import OpenTenants
from winter_fleet.hub.store.internal.run_context_store import RunContextStore
from winter_fleet.wire.auth import (
    AuthenticationRequiredProblem,
    AuthenticationRevokedProblem,
    AuthenticationUnresolvedProblem,
)
from winter_fleet.wire.chunk import ChunkNotFoundProblem, NoCurrentNodeProblem, NoRunContextProblem
from winter_fleet.wire.problem import HubStoreUnavailableProblem
from winter_fleet.wire.route import MalformedCursorProblem, PinnedGraphMissingProblem, RouteClaimIncompatibleProblem
from winter_fleet.wire.runner import RunnerRetiredProblem
from winter_fleet.wire.tenant import TenantCredentialMismatchProblem, TenantNotFoundProblem


@pytest.mark.parametrize(
    "suffix", ["", "/envelope", "/work-items", "/pm-items", "/garden/proposals", "/garden/proposals/page"]
)
def test_chunk_read_problem_variants_are_aggregated(
    tmp_path: Path, suffix: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = build_hub(tmp_path)
    assert hub.app is not None
    client = TestClient(hub.app)
    path = f"/api/fleet/chunks/{{chunk_id}}{suffix}"
    url = path.format(chunk_id="ch_missing")
    live, revoked, retired = seed_credential_runners(hub)
    created = hub.client.post("/api/chunks", json={"tokens": ["default:1"]})
    assert created.status_code == 201
    other = hub.add_tenant("other")
    observations: list[RefusalObservation] = []

    def observe(response: Response, status: int, model: type[BaseModel]) -> None:
        observe_refusal(observations, response, "get", path, status, model)

    for headers, status, model in (
        ({}, 401, AuthenticationRequiredProblem),
        (bearer("unknown"), 401, AuthenticationUnresolvedProblem),
        (bearer(revoked), 401, AuthenticationRevokedProblem),
        (bearer(retired), 403, RunnerRetiredProblem),
        ({**bearer(live), "X-Blizzard-Tenant": other.tenant}, 400, TenantCredentialMismatchProblem),
        (bearer(live), 404, ChunkNotFoundProblem),
    ):
        observe(client.get(url, headers=headers), status, model)
    if suffix.startswith("/garden/"):
        observe(
            client.get(path.format(chunk_id=created.json()["chunk_id"]), headers=bearer(live)), 404, NoRunContextProblem
        )
    if suffix == "/garden/proposals/page":
        connections = hub_store_connections(hub.engine)
        now = datetime(2026, 9, 2, tzinfo=UTC)
        item = seed_work_item(connections, graph_id="gr_garden", author=WorkItemAuthor.user("u_1"), at=now)
        seed_scope(connections, "blizzard", at=now)
        RunContextStore(connections).record(
            item.work_item_id,
            RunContext(
                project_id=default_project(hub.engine), routine_name="nightly", scope_slug="blizzard", mode="dry_run"
            ),
        )
        malformed = client.get(
            path.format(chunk_id=f"ch_{item.ref}"), params={"cursor": "invalid!"}, headers=bearer(live)
        )
        assert malformed.json()["detail"] == "malformed cursor"
        observe(malformed, 422, MalformedCursorProblem)
    if suffix == "/envelope":
        observe(incompatible_holder(tmp_path, "envelope"), 409, RouteClaimIncompatibleProblem)
        chunk = created.json()["chunk_id"]
        stopped_response = hub.client.post(
            f"/api/chunks/{chunk}/stop",
            json={"by": "operator"},
            headers={"X-Blizzard-Tenant": default_tenant(hub.engine)},
        )
        assert stopped_response.status_code == 202, stopped_response.text
        stopped = client.get(path.format(chunk_id=chunk), headers=bearer(live))
        observe(stopped, 409, NoCurrentNodeProblem)

        def no_graph(_graph_id: str) -> None:
            return None

        with monkeypatch.context() as patch:
            patch.setattr(hub.default_adapter(IReadGraphRepository), "get", no_graph)
            missing_graph = client.get(path.format(chunk_id=chunk), headers=bearer(live))
        assert missing_graph.json()["detail"] == "chunk's pinned graph is missing"
        observe(missing_graph, 500, PinnedGraphMissingProblem)

    with store_free(hub.app):
        observe(client.get(url, headers=bearer(live)), 503, HubStoreUnavailableProblem)

    def close_before_resolution(request: Request) -> AdmittedTenant:
        principal = RunnerAuth.of(request, machine_for(hub.process)).demand()
        close_tenant(hub.engine, principal.tenant_id)
        hub.resolve_hub(OpenTenants).refresh()
        return admission_for(request, hub.process)

    hub.app.dependency_overrides[resolve_tenant] = close_before_resolution
    observe(client.get(url, headers=bearer(live)), 404, TenantNotFoundProblem)
    assert coverage_mismatches(hub.app.openapi(), {("get", path)}, observations) == []
