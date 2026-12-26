"""The one gate over fleet administration and membership: a role holding only ``runner:retire`` retires a host and is
refused adding one, naming the verb and the tenant; a member granted only in a project is refused every tenant act;
a transcript read narrows to the projects it counts in; a built-in role answers a missing record as it did before;
and a hub administrator still manages the members and invitations of a tenant they do not belong to."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx2
import pytest

from tests.support.reach_seeds import builtin_role, seed_member_with, seed_role
from tests.support.scaffolding import (
    HubHarness,
    build_hub,
    default_project,
    seed_hub_admin,
    seed_project,
    seed_session,
    seed_user,
)
from winter_fleet.auth_core import Permission, Role
from winter_fleet.hub.api.auth_session import TENANT_HEADER
from winter_fleet.hub.config import AUTH_MODE_OAUTH
from winter_fleet.wire.auth import PERMISSION_REQUIRED


@pytest.fixture
def hub(tmp_path: Path) -> HubHarness:
    return build_hub(tmp_path, auth_mode=AUTH_MODE_OAUTH)


def _signed_in(hub: HubHarness, username: str, role: Role) -> dict[str, str]:
    return {"Cookie": f"bz_session={seed_session(hub, seed_user(hub, username=username, role=role))}"}


@pytest.fixture
def admin(hub: HubHarness) -> dict[str, str]:
    return _signed_in(hub, "root", Role.SUPERUSER)


def _ok(response: httpx2.Response, status: int = 200) -> dict[str, Any]:
    assert response.status_code == status, response.text
    return response.json()


def _refused(response: httpx2.Response, verb: Permission, area: str) -> None:
    body = _ok(response, 403)
    assert body["type"] == PERMISSION_REQUIRED
    assert (body["verb"], body["area"], body["detail"]) == (str(verb), area, f"needs {verb} in {area}")


def test_a_retirer_retires_a_host_and_cannot_add_one(hub: HubHarness, admin: dict[str, str]) -> None:
    host = _ok(hub.client.post("/api/hosts", json={"name": "box"}, headers=admin), 201)
    retirer = seed_member_with(hub, "retirer", {None: seed_role(hub, [Permission.RUNNER_RETIRE])})

    _ok(hub.client.post(f"/api/hosts/{host['host_id']}/retire", json={}, headers=retirer))
    _refused(hub.client.post("/api/hosts", json={"name": "other"}, headers=retirer), Permission.RUNNER_ADD, "tenant")


def test_a_project_only_member_is_refused_every_tenant_act(hub: HubHarness) -> None:
    contributor = builtin_role(hub, Role.CONTRIBUTOR)
    member = seed_member_with(hub, "dev", {default_project(hub.engine): contributor})

    _refused(
        hub.client.post("/api/runners/r-unknown/pause", json={}, headers=member), Permission.RUNNER_PAUSE, "tenant"
    )
    _refused(hub.client.post("/api/hosts", json={"name": "box"}, headers=member), Permission.RUNNER_ADD, "tenant")
    for path in ("/api/runners", "/api/hosts", "/api/subscriptions", "/api/env-timeline", "/api/spend"):
        assert _ok(hub.client.get(path, headers=member), 403)["detail"] == "needs fleet:view in tenant", path


def test_a_transcript_read_narrows_to_the_projects_it_counts_in(hub: HubHarness) -> None:
    reader = seed_role(hub, [Permission.TRANSCRIPT_READ])
    member = seed_member_with(hub, "reader", {default_project(hub.engine): reader})
    seed_project(hub.engine, "beta")

    _ok(hub.client.get("/api/analytics/counts/nodes", params={"project": "default"}, headers=member))
    _refused(hub.client.get("/api/analytics/counts/nodes", headers=member), Permission.TRANSCRIPT_READ, "tenant")
    hidden = hub.client.get("/api/analytics/counts/nodes", params={"project": "beta"}, headers=member)
    unknown = hub.client.get("/api/analytics/counts/nodes", params={"project": "nowhere"}, headers=member)
    assert _ok(hidden, 422).keys() == _ok(unknown, 422).keys()


def test_a_built_in_role_answers_a_missing_runner_as_before(hub: HubHarness, admin: dict[str, str]) -> None:
    guest = _signed_in(hub, "guest", Role.GUEST)

    _refused(
        hub.client.post("/api/runners/r-unknown/retire", json={}, headers=guest), Permission.RUNNER_RETIRE, "tenant"
    )
    _ok(hub.client.post("/api/runners/r-unknown/retire", json={}, headers=admin), 404)


def test_a_hub_administrator_manages_members_and_invitations_of_a_tenant_they_do_not_belong_to(
    hub: HubHarness,
) -> None:
    other = hub.add_tenant("other")
    root = seed_user(hub, username="hubroot", role=Role.PENDING)
    seed_hub_admin(hub.engine, root.user_id)
    grace = seed_user(hub, username="grace", role=Role.PENDING)
    headers = {"Cookie": f"bz_session={seed_session(hub, root)}", TENANT_HEADER: other.tenant}

    _ok(hub.client.put(f"/api/members/{grace.user_id}", json={"role": "contributor"}, headers=headers))
    _ok(hub.client.get("/api/invitations", headers=headers))
