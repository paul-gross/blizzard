"""The one gate over the configuration routes: a link editor in one project edits that project's links and landing
order, cannot see another project's, and is refused a project edit naming the verb and the project; linking a source
or repository is a tenant act; retiring an urgency that moves open work still needs ``chunk:control`` across the
tenant; and a built-in role answers a missing record as it did before."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx2
import pytest

from tests.support.reach_seeds import builtin_role, seed_member_with, seed_role
from tests.support.scaffolding import HubHarness, build_hub, default_project, seed_project, seed_session, seed_user
from winter_fleet.auth_core import Permission, Role
from winter_fleet.hub.config import AUTH_MODE_OAUTH

_REPOSITORY = "acme-widget"


@pytest.fixture
def hub(tmp_path: Path) -> HubHarness:
    return build_hub(tmp_path, auth_mode=AUTH_MODE_OAUTH)


@pytest.fixture
def alpha(hub: HubHarness) -> str:
    """The default project's id, read while it is the tenant's only one."""
    return default_project(hub.engine)


@pytest.fixture
def admin(hub: HubHarness) -> dict[str, str]:
    return {"Cookie": f"bz_session={seed_session(hub, seed_user(hub, username='root', role=Role.SUPERUSER))}"}


@pytest.fixture
def beta(hub: HubHarness, admin: dict[str, str], alpha: str) -> str:
    """A second project, linking the same repository as the default one."""
    seed_project(hub.engine, "beta")
    _ok(hub.client.put(f"/api/projects/beta/repository-links/{_REPOSITORY}", headers=admin))
    return "beta"


def _ok(response: httpx2.Response, status: int = 200) -> dict[str, Any]:
    assert response.status_code == status, response.text
    return response.json()


def _refused(response: httpx2.Response, verb: Permission, area: str) -> None:
    body = _ok(response, 403)
    assert (body["verb"], body["area"], body["detail"]) == (str(verb), area, f"needs {verb} in {area}")


def _link_editor_in(hub: HubHarness, project_id: str) -> dict[str, str]:
    role = seed_role(hub, [Permission.LINK_EDIT, Permission.FLEET_VIEW])
    return seed_member_with(hub, "linker", {project_id: role})


def test_a_link_editor_in_one_project_edits_its_links_and_landing_order(hub: HubHarness, alpha: str, beta: str) -> None:
    member = _link_editor_in(hub, alpha)
    path = f"/api/projects/default/repository-links/{_REPOSITORY}"

    edited = _ok(hub.client.patch(path, json={"base_branch": "trunk"}, headers=member))
    assert edited["base_branch"] == "trunk"
    _ok(hub.client.put("/api/projects/default/landing-order", json={"repositories": [_REPOSITORY]}, headers=member))
    _ok(hub.client.post(f"{path}/retire", headers=member))


def test_another_projects_links_answer_as_an_unknown_project(hub: HubHarness, alpha: str, beta: str) -> None:
    member = _link_editor_in(hub, alpha)
    unknown = hub.client.patch(
        "/api/projects/nowhere/repository-links/acme-widget", json={"base_branch": "x"}, headers=member
    )
    hidden = hub.client.patch(
        f"/api/projects/{beta}/repository-links/{_REPOSITORY}", json={"base_branch": "x"}, headers=member
    )

    assert _ok(unknown, 404)["type"] == _ok(hidden, 404)["type"]
    _ok(hub.client.put(f"/api/projects/{beta}/landing-order", json={"repositories": []}, headers=member), 404)
    _ok(hub.client.get(f"/api/projects/{beta}", headers=member), 404)
    listed = _ok(hub.client.get("/api/projects", headers=member))["projects"]
    assert [p["slug"] for p in listed] == ["default"]


def test_a_project_edit_is_refused_naming_the_verb_and_the_project(hub: HubHarness, alpha: str) -> None:
    link_editor = _link_editor_in(hub, alpha)
    elsewhere = seed_project(hub.engine, "gamma")
    split = seed_member_with(
        hub,
        "split",
        {
            elsewhere: seed_role(hub, [Permission.PROJECT_EDIT]),
            alpha: seed_role(hub, [Permission.FLEET_VIEW]),
        },
    )

    # Held nowhere: refused before the project is located.
    _refused(
        hub.client.patch("/api/projects/default", json={"name": "X"}, headers=link_editor),
        Permission.PROJECT_EDIT,
        "project",
    )
    # Held in another project: refused naming this one.
    _refused(
        hub.client.patch("/api/projects/default", json={"name": "X"}, headers=split), Permission.PROJECT_EDIT, "default"
    )


def test_linking_a_source_or_repository_needs_link_edit_across_the_tenant(
    hub: HubHarness, alpha: str, beta: str
) -> None:
    member = _link_editor_in(hub, alpha)

    _refused(
        hub.client.put("/api/projects/default/source-links/default", headers=member), Permission.LINK_EDIT, "tenant"
    )
    _refused(
        hub.client.put(f"/api/projects/default/repository-links/{_REPOSITORY}", headers=member),
        Permission.LINK_EDIT,
        "tenant",
    )
    # Refused before the name is read: an unknown source is refused the same way.
    _refused(hub.client.put("/api/projects/default/source-links/nope", headers=member), Permission.LINK_EDIT, "tenant")


def test_a_retire_moving_open_work_needs_chunk_control_across_the_tenant(
    hub: HubHarness, alpha: str, admin: dict[str, str]
) -> None:
    _ok(hub.client.post("/api/urgencies", json={"slug": "urgent"}, headers=admin), 201)
    _ok(hub.client.post("/api/chunks", json={"tokens": ["default:7"], "urgency": "urgent"}, headers=admin), 201)
    config_only = seed_role(hub, [Permission.CONFIG_EDIT, Permission.FLEET_VIEW])
    control = seed_role(hub, [Permission.CHUNK_CONTROL])
    in_project = seed_member_with(hub, "in-project", {None: config_only, alpha: control})

    refused = hub.client.post("/api/urgencies/urgent/retire", json={"move_to": "standard"}, headers=in_project)

    _refused(refused, Permission.CHUNK_CONTROL, "tenant")
    across = seed_member_with(hub, "across", {None: seed_role(hub, [Permission.CONFIG_EDIT, Permission.CHUNK_CONTROL])})
    moved = _ok(hub.client.post("/api/urgencies/urgent/retire", json={"move_to": "standard"}, headers=across))
    assert moved["moved_chunks"] == 1


def test_applying_a_config_file_needs_fleet_view_somewhere(hub: HubHarness) -> None:
    member = seed_member_with(hub, "unseeing", {None: seed_role(hub, [Permission.CONFIG_EDIT])})

    refused = hub.client.post(
        "/api/config/apply", content=b"version: 3\n", headers={**member, "Content-Type": "application/yaml"}
    )

    _refused(refused, Permission.FLEET_VIEW, "project")


@pytest.mark.parametrize(
    ("role", "method", "path", "status"),
    [
        (Role.GUEST, "PATCH", "/api/projects/nowhere", 403),
        (Role.GUEST, "PATCH", "/api/projects/nowhere/repository-links/acme-widget", 403),
        (Role.GUEST, "PUT", "/api/projects/nowhere/landing-order", 403),
        (Role.GUEST, "PATCH", "/api/forges/nowhere", 403),
        (Role.GUEST, "GET", "/api/projects/nowhere", 404),
        (Role.GUEST, "GET", "/api/work-sources/hub/items/999", 404),
        (Role.ADMIN, "PATCH", "/api/projects/nowhere", 404),
        (Role.ADMIN, "PATCH", "/api/projects/default/repository-links/nowhere", 404),
        (Role.ADMIN, "PUT", "/api/projects/nowhere/source-links/default", 404),
        (Role.ADMIN, "PATCH", "/api/work-sources/hub/items/999", 404),
        (Role.ADMIN, "PATCH", "/api/repositories/nowhere", 404),
        (Role.ADMIN, "POST", "/api/urgencies/nowhere/retire", 404),
    ],
)
def test_a_built_in_role_answers_a_missing_record_as_before(
    hub: HubHarness, role: Role, method: str, path: str, status: int
) -> None:
    member = seed_member_with(hub, "builtin", {None: builtin_role(hub, role)})

    response = hub.client.request(method, path, json={}, headers=member)

    assert response.status_code == status, response.text
