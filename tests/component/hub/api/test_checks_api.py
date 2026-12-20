"""Check collections through the tenant and operator request door."""

from pathlib import Path
from typing import Any

import httpx2
import pytest

from tests.support.scaffolding import HubHarness, build_hub, seed_runner, seed_session, seed_user
from winter_fleet.auth_core import Role

_REPO = "/api/repositories/acme-widget/checks"
_WORKSPACE = "/api/projects/default/checks"
_LINK = "/api/projects/default/repository-links/acme-widget/checks"
_OTHER = "/api/projects/other/repository-links/acme-widget/checks"
_BODY = {"slug": "test", "command": "  printf 'yes' \n"}
_ZERO = {"If-Match": "0"}
_ONE = {"If-Match": "1"}


@pytest.fixture
def hub(tmp_path: Path) -> HubHarness:
    return build_hub(tmp_path)


def _problem(response: httpx2.Response, status: int, code: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == "application/problem+json"
    body = response.json()
    assert body["type"] == f"urn:blizzard:problem:{code}"
    assert body["instance"] == response.request.url.path
    assert body["status"] == status
    assert body["title"] and body["detail"]
    return body


def test_link_override_is_local_and_removal_tracks_current_repository(hub: HubHarness) -> None:
    client = hub.client
    assert client.post("/api/projects", json={"slug": "other", "name": "Other"}).status_code == 201
    _problem(client.get(_OTHER), 404, "check-not-found")
    assert client.put(_OTHER.removesuffix("/checks")).status_code == 200
    base = {**_BODY, "command": "base", "policy": "changed"}
    created = client.post(_REPO, json=base, headers=_ZERO)
    assert created.status_code == 201, created.text
    assert created.json()["local"] == [base]
    assert client.get(_LINK).json() == {"revision": 0, "local": [], "effective": created.json()["effective"]}
    for method in ("PUT", "DELETE"):
        _problem(client.request(method, _LINK + "/test", json=_BODY, headers=_ZERO), 404, "check-not-found")
    overridden = client.post(_LINK, json=_BODY, headers=_ZERO)
    assert overridden.status_code == 201, overridden.text
    assert overridden.json() == {
        "revision": 1,
        "local": [{**_BODY, "policy": "always"}],
        "effective": [{**_BODY, "policy": "always", "source": "link", "overrides": True}],
    }
    latest = client.put(_REPO + "/test", json={**base, "command": "new"}, headers=_ONE)
    assert latest.status_code == 200 and latest.json()["revision"] == 2
    assert client.get(_OTHER).json()["effective"] == latest.json()["effective"]
    assert client.get(_LINK).json() == overridden.json()
    replaced = client.put(_LINK + "/test", headers=_ONE, json={**_BODY, "command": "local edit"})
    assert replaced.json()["effective"][0]["command"] == "local edit"
    assert client.get(_OTHER).json()["effective"] == latest.json()["effective"]
    assert client.delete(_LINK + "/test", headers={"If-Match": "2"}).json() == {
        "revision": 3,
        "local": [],
        "effective": latest.json()["effective"],
    }
    assert client.delete(_REPO + "/test", headers={"If-Match": "2"}).json()["effective"] == []


def test_edit_refusals_never_change_the_collection(hub: HubHarness) -> None:
    client = hub.client
    saved = client.post(_WORKSPACE, json=_BODY, headers=_ZERO)
    assert saved.status_code == 201
    assert saved.json()["effective"][0]["source"] == "workspace"
    duplicate = client.post(_WORKSPACE, json=_BODY, headers=_ONE)
    assert _problem(duplicate, 409, "check-exists")["field"] == "slug"
    stale = client.delete(_WORKSPACE + "/test", headers=_ZERO)
    assert _problem(stale, 409, "stale-checks")["revision"] == 1
    for headers in ({}, {"If-Match": "-1"}, {"If-Match": "a"}):
        refused = client.delete(_WORKSPACE + "/test", headers=headers)
        assert _problem(refused, 422, "invalid-check")["field"] == "If-Match"
    malformed = client.post(_WORKSPACE, content="{", headers={**_ONE, "Content-Type": "application/json"})
    assert malformed.status_code == 422
    assert malformed.json()["detail"][0]["type"] == "json_invalid"
    extra = client.post(_WORKSPACE, json={**_BODY, "extra": "private input"}, headers=_ONE)
    _problem(extra, 422, "invalid-check")
    assert "private input" not in extra.text
    for field, bad in (
        ("slug", "other"),
        ("slug", "test:t"),
        ("command", " \n"),
        ("command", "\0"),
        ("command", 4),
        ("policy", "changed"),
        ("policy", "sometimes"),
        ("policy", None),
    ):
        refused = client.put(_WORKSPACE + "/test", json={**_BODY, field: bad}, headers=_ONE)
        assert _problem(refused, 422, "invalid-check")["field"] == field
    assert client.get(_WORKSPACE).json() == saved.json()
    assert client.put(_WORKSPACE + "/test", json={**_BODY, "command": "new"}, headers=_ONE).json()["revision"] == 2
    assert client.delete(_WORKSPACE + "/test", headers={"If-Match": "2"}).json()["local"] == []


def test_history_tracks_local_collections_without_recording_commands(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auth_mode="oauth")
    client = hub.client
    ada = seed_user(hub, username="ada", role=Role.ADMIN)
    auth = {"Authorization": f"Bearer {seed_session(hub, ada)}"}
    project = client.get("/api/projects/default", headers=auth).json()["project_id"]
    repo = client.get("/api/repositories/acme-widget", headers=auth).json()["repository_id"]
    for path, kind, key, label, project_id in (
        (_REPO, "repository_checks", repo, "acme-widget", None),
        (_WORKSPACE, "workspace_checks", project, "default", project),
        (_LINK, "link_checks", repo, "acme-widget", project),
    ):
        create = {**auth, **_ZERO, "X-Blizzard-Door": "board"}
        assert client.post(path, headers=create, json=_BODY).status_code == 201
        assert client.delete(path + "/test", headers=create).status_code == 409
        update = {**auth, **_ONE, "X-Blizzard-Door": "cli"}
        assert client.put(path + "/test", headers=update, json=_BODY).json()["revision"] == 1
        replacement = {**_BODY, "command": "private replacement"}
        assert client.put(path + "/test", headers=update, json=replacement).json()["revision"] == 2
        assert client.delete(path + "/test", headers={**auth, "If-Match": "2"}).json()["revision"] == 3
        params = {"record_kind": kind, "record_key": label}
        history = client.get("/api/config/changes", headers=auth, params=params)
        assert "printf" not in history.text and "private replacement" not in history.text
        rows = history.json()["changes"]
        assert [(row["revision"], row["door"]) for row in rows] == [(3, "api"), (2, "cli"), (1, "board")]
        for row in rows:
            assert (row["actor"], row["op"]) == (ada.user_id, "edit")
            assert (row["record_key"], row["record_label"], row["project_id"]) == (key, label, project_id)
        assert rows[0]["diff"][0]["old"] == rows[2]["diff"][0]["new"] == {"policy": "always"}
        assert rows[1]["diff"][0]["field"] == "local.test.command"


def test_former_slugs_and_other_tenant(hub: HubHarness) -> None:
    client = hub.client
    assert client.post(_LINK, json=_BODY, headers=_ZERO).status_code == 201
    project = client.patch("/api/projects/default", json={"slug": "moved"}).json()["project_id"]
    repo = client.patch("/api/repositories/acme-widget", json={"slug": "new"}).json()["repository_id"]
    path = f"/api/projects/{project}/repository-links/{repo}/checks"
    assert client.get(_LINK).json() == client.get(path).json()
    other = hub.add_tenant("other")
    _problem(other.client.get(path), 404, "project-not-found")
    _problem(other.client.post(_REPO, json=_BODY, headers=_ZERO), 404, "repository-not-found")


def test_permissions_and_runner_refusal(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auth_mode="oauth")
    cookie = seed_session(hub, seed_user(hub, username="ada", role=Role.CONTRIBUTOR))
    member = {"Cookie": f"bz_session={cookie}"}
    runner = {"Authorization": f"Bearer {seed_runner(hub, 'runner')}"}
    for path in (_WORKSPACE, _REPO, _LINK):
        assert hub.client.get(path, headers=member).status_code == 200
        _problem(hub.client.get(path), 401, "authentication-required")
        _problem(hub.client.get(path, headers=runner), 403, "runner-credential-forbidden")
        for method, suffix in (("POST", ""), ("PUT", "/test"), ("DELETE", "/test")):
            for auth, code in ((member, "permission-required"), (runner, "runner-credential-forbidden")):
                refused = hub.client.request(method, path + suffix, json=_BODY, headers={**auth, **_ZERO})
                _problem(refused, 403, code)
