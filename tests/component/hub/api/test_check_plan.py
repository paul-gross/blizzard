"""Drive a real shell claim, epoch mint and fenced command read."""

from pathlib import Path

from tests.support.scaffolding import build_hub
from tests.support.shell_claim import claim_shell


def test_plan_requires_live_mint_and_never_caches_commands(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, attempt = claim_shell(hub)
    path = f"/api/fleet/chunks/{chunk_id}/check-plan"
    assert hub.client.post(path, json=attempt).status_code == 409
    fact = {"seq": 1, "kind": "lease.minted", "payload": {**attempt, "chunk_id": chunk_id}}
    ack = hub.client.post("/api/fleet/events", json={"facts": [fact]})
    assert ack.json()["applied"] == [1], ack.text
    empty = hub.client.post(path, json=attempt)
    assert empty.status_code == 200, empty.text
    assert empty.json()["candidates"] == []
    checks = "/api/projects/default/checks"
    for revision, slug in enumerate(("test", "build", "unused")):
        created = hub.client.post(
            checks, headers={"If-Match": str(revision)}, json={"slug": slug, "command": f"npm run {slug}"}
        )
        assert created.status_code == 201, created.text
    response = hub.client.post(path, json=attempt)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["timeout_seconds"] == 1800
    assert [c["timeout_seconds"] for c in response.json()["candidates"]] == [45, 1800]
    assert [c["command"] for c in response.json()["candidates"]] == ["npm run build", "npm run test"]
    for field, value, status in (
        ("lease_id", "lease_other", 409),
        ("from_node_id", "wrong", 409),
        ("epoch", 42, 409),
        ("route_token", "bad", 403),
    ):
        denied = hub.client.post(path, json={**attempt, field: value})
        assert denied.status_code == status, denied.text
        assert denied.json()["instance"]
        assert "npm run" not in denied.text
        assert str(attempt["route_token"]) not in denied.text


def test_link_wins_without_changing_captured_branch(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id, attempt = claim_shell(hub)
    path = f"/api/fleet/chunks/{chunk_id}/check-plan"
    fact = {"seq": 1, "kind": "lease.minted", "payload": {**attempt, "chunk_id": chunk_id}}
    ack = hub.client.post("/api/fleet/events", json={"facts": [fact]})
    assert ack.json()["applied"] == [1]
    link = "/api/projects/default/repository-links/acme-widget"
    for owner, command in (
        ("/api/repositories/acme-widget", "base"),
        (link, "override"),
        ("/api/projects/default", "workspace"),
    ):
        created = hub.client.post(
            owner + "/checks", headers={"If-Match": "0"}, json={"slug": "build", "command": command}
        )
        assert created.status_code == 201, created.text
    response = hub.client.post(path, json=attempt)
    assert response.status_code == 200, response.text
    first, second = response.json()["candidates"]
    assert first["timeout_seconds"] == second["timeout_seconds"] == 45
    assert first["command"] == "override"
    assert first["target"]["repository_slug"] == "acme-widget"
    assert all("@" not in url and url.endswith("/acme/widget.git") for url in first["origins"])
    assert first["origins"]
    assert second["command"] == "workspace" and second["target"] is None
    edit = hub.client.patch(link, json={"base_branch": "other"})
    assert edit.status_code == 200, edit.text
    assert edit.json()["check_slugs"] == ["build"]
    again = hub.client.post(path, json=attempt)
    assert again.json()["candidates"][0]["target"] == first["target"]


def test_selection_captures_branch_for_repository_linked_after_claim(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    link = "/api/projects/default/repository-links/acme-widget"
    assert hub.client.post(link + "/retire").status_code == 200
    chunk_id, attempt = claim_shell(hub)
    fact = {"seq": 1, "kind": "lease.minted", "payload": {**attempt, "chunk_id": chunk_id}}
    assert hub.client.post("/api/fleet/events", json={"facts": [fact]}).json()["applied"] == [1]

    assert hub.client.put(link).status_code == 200
    assert hub.client.patch("/api/repositories/acme-widget", json={"history": "linear"}).status_code == 200
    created = hub.client.post(link + "/checks", headers={"If-Match": "0"}, json={"slug": "build", "command": "make"})
    assert created.status_code == 201, created.text
    assert hub.client.patch(link, json={"base_branch": "release"}).status_code == 200
    path = f"/api/fleet/chunks/{chunk_id}/check-plan"
    first = hub.client.post(path, json=attempt)
    assert first.status_code == 200, first.text
    target = first.json()["candidates"][0]["target"]
    assert target["repository_slug"] == "acme-widget"
    assert target["base_branch"] == "release" and target["inherited"] is False
    assert target["history"] == "linear"
    assert hub.client.patch("/api/repositories/acme-widget", json={"history": "any"}).status_code == 200

    edited = hub.client.patch(link, json={"base_branch": "next"})
    assert edited.json()["effective_base_branch"] == "next"
    again = hub.client.post(path, json=attempt)
    assert again.status_code == 200, again.text
    assert again.json()["candidates"][0]["target"] == target
