"""Forge record HTTP and CLI surfaces over a tenant-scoped hub."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx2
import pytest

from tests.support.scaffolding import (
    HubHarness,
    build_hub,
    count_queries,
    ensure_fixture_credential,
    fixture_credential,
    retire_credential,
    seed_session,
    seed_user,
)
from tests.support.worker_http import bind_stubs
from winter_fleet.auth_core import Role
from winter_fleet.hub.cli import hub as hub_group
from winter_fleet.hub.forge.budget import BudgetKey, BudgetReading, ForgeBudgetLow, ForgeBudgets, ForgePriority


@pytest.fixture
def hub(tmp_path: Path) -> HubHarness:
    return build_hub(tmp_path, repositories=(), link=False)


def _create(hub: HubHarness, slug: str = "ghe", api_base: str = "https://ghe.example/api/v3") -> dict[str, Any]:
    response = hub.client.post("/api/forges", json={"slug": slug, "kind": "github", "api_base": api_base})
    assert response.status_code == 201, response.text
    return response.json()


def test_create_list_detail_rename_and_revision(hub: HubHarness) -> None:
    created = _create(hub)
    assert (created["revision"], created["web_origin"], created["repositories"]) == (1, "https://ghe.example", [])
    assert hub.client.get("/api/forges").json()["forges"][0]["forge_id"] == created["forge_id"]
    assert hub.client.get(f"/api/forges/{created['forge_id']}").json() == created
    edited = hub.client.patch("/api/forges/ghe", json={"slug": "new-ghe", "web_base": "https://code.example"})
    assert edited.status_code == 200, edited.text
    assert (edited.json()["revision"], edited.json()["web_origin"]) == (2, "https://code.example")
    assert hub.client.get("/api/forges/ghe").json()["slug"] == "new-ghe"
    stale = hub.client.patch("/api/forges/ghe", json={}, headers={"If-Match": "1"})
    assert stale.status_code == 409
    assert stale.json()["type"] == "urn:blizzard:problem:forge-revision-conflict"
    assert stale.json()["current"] == 2
    assert hub.client.patch("/api/forges/ghe", json={}).json()["revision"] == 2
    assert hub.client.get("/api/forges/unknown").status_code == 404
    assert hub.client.patch("/api/forges/ghe", json={"web_base": None}).json()["web_origin"] == "https://ghe.example"


def test_coded_fields_collisions_and_retirement_refs(hub: HubHarness) -> None:
    created = _create(hub)
    assert (
        hub.client.post(
            "/api/forges", json={"slug": "ghe", "kind": "github", "api_base": "https://other.example"}
        ).json()["type"]
        == "urn:blizzard:problem:forge-slug-taken"
    )
    assert (
        hub.client.post(
            "/api/forges", json={"slug": "other", "kind": "github", "api_base": "https://ghe.example/api/v3/"}
        ).json()["type"]
        == "urn:blizzard:problem:forge-origin-taken"
    )
    refused = hub.client.patch("/api/forges/ghe", json={"api_base": None})
    assert (refused.status_code, refused.json()["errors"][0]["loc"]) == (422, ["body", "api_base"])
    repository = hub.client.post(
        "/api/repositories",
        json={
            "slug": "demo",
            "forge": "ghe",
            "owner": "acme",
            "repo": "demo",
            "base_branch": "main",
            "credential": ensure_fixture_credential(hub.client, "ghe"),
        },
    ).json()
    source = hub.client.post(
        "/api/work-sources",
        json={
            "slug": "issues",
            "forge": "ghe",
            "provider": "github",
            "locator": "acme/issues",
            "credential": ensure_fixture_credential(hub.client, "ghe"),
        },
    )
    assert source.status_code == 201, source.text
    detail = hub.client.get("/api/forges/ghe").json()
    assert detail["repositories"] == [{"kind": "repository", "key": repository["repository_id"], "label": "demo"}]
    assert detail["work_sources"] == [
        {"kind": "work_source", "key": source.json()["work_source_id"], "label": "issues"}
    ]
    conflict = hub.client.post("/api/forges/ghe/retire")
    assert conflict.status_code == 409
    assert conflict.json()["type"] == "urn:blizzard:problem:forge-in-use"
    referrers = conflict.json()["referrers"]
    assert [ref["kind"] for ref in referrers[:1]] == ["credential"]
    assert referrers[1:] == detail["repositories"] + detail["work_sources"]
    assert hub.client.post("/api/repositories/demo/retire").status_code == 200
    assert hub.client.post("/api/work-sources/issues/retire").status_code == 200
    retire_credential(hub, fixture_credential("ghe"))
    assert hub.client.post("/api/forges/ghe/retire").json()["retired"] is True
    assert hub.client.get("/api/forges").json()["forges"] == []
    assert (
        hub.client.get("/api/forges", params={"include_retired": True}).json()["forges"][0]["forge_id"]
        == created["forge_id"]
    )
    assert hub.client.post("/api/forges/ghe/enable").json()["retired"] is False


def test_forge_diff_labels_are_current_and_missing_ids_remain_null(hub: HubHarness) -> None:
    first = _create(hub)
    second = _create(hub, "other", "https://other.example")
    repository = hub.client.post(
        "/api/repositories",
        json={
            "slug": "demo",
            "forge": "ghe",
            "owner": "acme",
            "repo": "demo",
            "base_branch": "main",
            "credential": ensure_fixture_credential(hub.client, "ghe"),
        },
    )
    assert repository.status_code == 201, repository.text
    other = ensure_fixture_credential(hub.client, "other")
    moved = hub.client.patch("/api/repositories/demo", json={"forge": "other", "credential": other})
    assert moved.status_code == 200, moved.text
    assert hub.client.patch("/api/forges/other", json={"slug": "renamed", "name": "Second Forge"}).status_code == 200
    changes = hub.client.get("/api/config/changes", params={"record_kind": "repository"}).json()["changes"]
    forge_diff = next(diff for diff in changes[0]["diff"] if diff["field"] == "forge")
    assert (forge_diff["old"], forge_diff["old_label"], forge_diff["new"], forge_diff["new_label"]) == (
        first["forge_id"],
        "ghe · ghe",
        second["forge_id"],
        "renamed · Second Forge",
    )


def test_change_page_reads_forge_labels_in_one_batch(hub: HubHarness) -> None:
    _create(hub)

    def read():
        return hub.client.get("/api/config/changes", params={"record_kind": "forge", "limit": 100})

    one = count_queries(hub.engine, read)
    for index in range(5):
        _create(hub, f"ghe-{index}", f"https://ghe-{index}.example")
    assert count_queries(hub.engine, read) == one


def test_forge_reads_and_writes_require_their_permissions(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auth_mode="oauth", repositories=(), link=False)
    admin = {"Authorization": f"Bearer {seed_session(hub, seed_user(hub, username='ada', role=Role.ADMIN))}"}
    contributor = {
        "Authorization": f"Bearer {seed_session(hub, seed_user(hub, username='con', role=Role.CONTRIBUTOR))}"
    }
    guest = {"Authorization": f"Bearer {seed_session(hub, seed_user(hub, username='gus', role=Role.GUEST))}"}
    body = {"slug": "ghe", "kind": "github", "api_base": "https://ghe.example"}
    assert hub.client.post("/api/forges", json=body).status_code == 401
    assert hub.client.post("/api/forges", json=body, headers=contributor).status_code == 403
    assert hub.client.post("/api/forges", json=body, headers=admin).status_code == 201
    for path in ("/api/forges", "/api/forges/ghe"):
        assert hub.client.get(path, headers=guest).status_code == 200
        assert hub.client.get(path).status_code == 401
    assert hub.client.patch("/api/forges/ghe", json={}, headers=contributor).status_code == 403
    for verb in ("retire", "enable"):
        assert hub.client.post(f"/api/forges/ghe/{verb}", headers=contributor).status_code == 403


def test_the_route_and_the_cli_show_each_budgets_last_reading(hub: HubHarness) -> None:
    forge_id = _create(hub)["forge_id"]
    assert hub.client.get("/api/forges/ghe").json()["budgets"] == []
    budgets = hub.default_adapter(ForgeBudgets)
    reset = hub.clock.now().replace(microsecond=0) + timedelta(minutes=5)
    budgets.learn(BudgetKey(forge_id, "secret/gh-token"), BudgetReading("core", 5000, 1200, reset))
    budgets.learn(BudgetKey(forge_id, None), BudgetReading("core", 60, 7, reset))
    budgets.learn(BudgetKey(forge_id, "app/12/installation/34"), BudgetReading("core", 15000, 9000, reset))
    budgets.learn(BudgetKey("other-forge", None), BudgetReading("core", 60, 1, reset))

    shown = hub.client.get("/api/forges/ghe").json()["budgets"]

    at = reset.isoformat()
    assert shown == [
        {"secret_name": None, "authority": None, "bucket": "core", "limit": 60, "remaining": 7, "reset": at},
        {
            "secret_name": None,
            "authority": "app/12/installation/34",
            "bucket": "core",
            "limit": 15000,
            "remaining": 9000,
            "reset": at,
        },
        {
            "secret_name": "gh-token",
            "authority": "secret/gh-token",
            "bucket": "core",
            "limit": 5000,
            "remaining": 1200,
            "reset": at,
        },
    ]

    def forward(method: str, url: str, *, timeout: float, **kwargs: Any) -> httpx2.Response:
        return hub.client.request(method.upper(), urlsplit(url).path, **kwargs)

    result = bind_stubs(request=forward).runner.invoke(
        hub_group, ["forge", "get", "ghe"], env={"BZ_HUB_URL": "http://hub.local:8421"}
    )

    assert result.exit_code == 0, result.output
    assert f"budget (anonymous)  core  7/60  resets {reset.isoformat()}" in result.output
    assert f"budget gh-token  core  1200/5000  resets {reset.isoformat()}" in result.output


def test_a_null_forge_is_422_on_forge_and_changes_nothing(hub: HubHarness) -> None:
    _create(hub)
    repository = hub.client.post(
        "/api/repositories",
        json={
            "slug": "demo",
            "forge": "ghe",
            "owner": "acme",
            "repo": "demo",
            "base_branch": "main",
            "credential": ensure_fixture_credential(hub.client, "ghe"),
        },
    ).json()
    source = hub.client.post(
        "/api/work-sources",
        json={
            "slug": "issues",
            "forge": "ghe",
            "provider": "github",
            "locator": "acme/issues",
            "credential": ensure_fixture_credential(hub.client, "ghe"),
        },
    ).json()

    for url, held in (("/api/repositories/demo", repository), ("/api/work-sources/issues", source)):
        refused = hub.client.patch(url, json={"forge": None})

        assert refused.status_code == 422, refused.text
        assert [(d["loc"], d["msg"]) for d in refused.json()["errors"]] == [(["body", "forge"], "must not be null")]
        assert hub.client.get(url).json() == held


def test_create_patch_and_clear_the_rate_reserve(hub: HubHarness) -> None:
    def reserve(body: dict[str, Any]) -> tuple[int | None, int | None]:
        return body["rate_reserve_watching_pct"], body["rate_reserve_sweeping_pct"]

    body = {"slug": "ghe", "kind": "github", "api_base": "https://ghe.example"}
    refused = hub.client.post("/api/forges", json={**body, "rate_reserve_watching_pct": 50})
    assert (refused.status_code, refused.json()["errors"][0]["type"]) == (422, "rate_reserve_inverted")
    out_of_range = hub.client.post("/api/forges", json={**body, "rate_reserve_sweeping_pct": 101})
    assert out_of_range.json()["errors"][0]["loc"] == ["body", "rate_reserve_sweeping_pct"]
    created = hub.client.post(
        "/api/forges", json={**body, "rate_reserve_watching_pct": 30, "rate_reserve_sweeping_pct": 60}
    )
    assert (created.status_code, reserve(created.json())) == (201, (30, 60))

    broken = hub.client.patch("/api/forges/ghe", json={"rate_reserve_watching_pct": 70})
    assert broken.status_code == 422, broken.text
    message = broken.json()["errors"][0]["msg"]
    assert "rate_reserve_watching_pct" in message and "rate_reserve_sweeping_pct" in message
    kept = hub.client.get("/api/forges/ghe").json()
    assert (kept["revision"], reserve(kept)) == (1, (30, 60))

    one = hub.client.patch("/api/forges/ghe", json={"rate_reserve_watching_pct": None})
    assert (one.json()["revision"], reserve(one.json())) == (2, (None, 60))
    both = hub.client.patch("/api/forges/ghe", json={"rate_reserve_sweeping_pct": None})
    assert (both.json()["revision"], reserve(both.json())) == (3, (None, None))
    changes = hub.client.get("/api/config/changes", params={"record_kind": "forge"}).json()["changes"]
    assert [diff["field"] for diff in changes[0]["diff"]] == ["rate_reserve_sweeping_pct"]


def test_a_reserve_edit_moves_the_tenants_next_admit_with_no_restart(hub: HubHarness) -> None:
    forge_id = _create(hub)["forge_id"]
    budgets = hub.default_adapter(ForgeBudgets)
    key = BudgetKey(forge_id, "secret/gh-token")
    budgets.learn(key, BudgetReading("core", 100, 30, hub.clock.now() + timedelta(minutes=5)))
    with pytest.raises(ForgeBudgetLow):
        budgets.admit(key, ForgePriority.SWEEPING)

    assert hub.client.patch("/api/forges/ghe", json={"rate_reserve_sweeping_pct": 20}).status_code == 200

    budgets.admit(key, ForgePriority.SWEEPING)


def test_call_timing_is_taken_on_create_set_and_cleared_on_patch_and_read_back(hub: HubHarness) -> None:
    created = hub.client.post(
        "/api/forges",
        json={
            "slug": "ghe",
            "kind": "github",
            "api_base": "https://ghe.example/api/v3",
            "attempt_timeout_seconds": 12.5,
            "retry_delays_seconds": [2, 5],
        },
    )
    assert created.status_code == 201, created.text
    assert (created.json()["attempt_timeout_seconds"], created.json()["retry_delays_seconds"]) == (12.5, [2.0, 5.0])
    assert hub.client.get("/api/forges/ghe").json()["retry_delays_seconds"] == [2.0, 5.0]

    emptied = hub.client.patch("/api/forges/ghe", json={"retry_delays_seconds": []}).json()
    assert (emptied["revision"], emptied["retry_delays_seconds"]) == (2, [])

    cleared = hub.client.patch("/api/forges/ghe", json={"attempt_timeout_seconds": None, "retry_delays_seconds": None})
    assert cleared.status_code == 200, cleared.text
    read = hub.client.get("/api/forges/ghe").json()
    assert (read["revision"], read["attempt_timeout_seconds"], read["retry_delays_seconds"]) == (3, None, None)


def test_a_forge_created_without_call_timing_reads_null_and_a_bad_value_is_refused(hub: HubHarness) -> None:
    created = _create(hub)
    assert (created["attempt_timeout_seconds"], created["retry_delays_seconds"]) == (None, None)

    refused = hub.client.patch("/api/forges/ghe", json={"attempt_timeout_seconds": 0})

    assert refused.status_code == 422, refused.text
    assert hub.client.get("/api/forges/ghe").json()["revision"] == 1
