"""Version-3 configuration documents reconcile explicit forge declarations and references, and every other version is
refused."""

from pathlib import Path

import pytest

from tests.support.refusal_observation import app_spec, declared_refusal_mismatches
from tests.support.scaffolding import build_hub
from winter_fleet.hub.domain.config.forges import IReadForgeRepository
from winter_fleet.wire.config import CONFIG_DOCUMENT_INVALID, ConfigDocumentInvalidProblem

FORGE = {"slug": "enterprise", "kind": "github", "api_base": "https://api.example.test"}
REPO = {
    "slug": "code",
    "forge": "enterprise",
    "owner": "acme",
    "repo": "code",
    "base_branch": "main",
    "credential": "gh",
}
SOURCE = {"slug": "issues", "forge": "enterprise", "provider": "github", "locator": "acme/code", "credential": "gh"}
CREDENTIAL = {"slug": "gh", "forge": "enterprise", "binding": "github.token", "secret": "gh"}


def test_v3_apply_dry_run_export_round_trip_and_noop(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, repositories=(), link=False)
    assert hub.client.post("/api/secrets", json={"name": "gh", "value": "v"}).status_code == 201
    document = {
        "version": 3,
        "forges": [FORGE],
        "credentials": [CREDENTIAL],
        "repositories": [REPO],
        "work_sources": [SOURCE],
    }
    dry = hub.client.post("/api/config/apply?dry_run=true", json=document)
    assert dry.status_code == 200, dry.text
    assert dry.json()["apply_id"] is None
    assert [o["kind"] for o in dry.json()["outcomes"]] == ["forge", "credential", "work_source", "repository"]
    assert hub.default_adapter(IReadForgeRepository).list_all(include_retired=True) == []
    applied = hub.client.post("/api/config/apply", json=document)
    assert applied.status_code == 200, applied.text
    assert "warnings" not in applied.json()
    exported = hub.client.get("/api/config/export?version=3").json()
    assert exported["version"] == 3, exported
    unset = {"rate_reserve_watching_pct": None, "rate_reserve_sweeping_pct": None}
    assert exported["forges"] == [{**FORGE, "name": "enterprise", "web_base": None, **unset}]
    assert exported["repositories"][0]["forge"] == "enterprise"
    assert exported["work_sources"][0]["forge"] == "enterprise"
    assert "forge_api_url" not in exported["repositories"][0]
    assert "api_base" not in exported["work_sources"][0]
    again = hub.client.post("/api/config/apply", json=exported)
    assert again.status_code == 200, again.text
    assert all(o["op"] == "unchanged" for o in again.json()["outcomes"])
    assert hub.client.get("/api/config/export").json() == exported


def test_v3_forge_call_timing_round_trips_and_clears_back_to_the_default(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, repositories=(), link=False)
    assert hub.client.post("/api/config/apply", json={"version": 3, "forges": [FORGE]}).status_code == 200
    unset = hub.client.get("/api/config/export/full").json()["forges"][0]
    assert (unset["attempt_timeout_seconds"], unset["retry_delays_seconds"]) == (None, None)
    reapplied = hub.client.post("/api/config/apply", json={"version": 3, "forges": [unset]})
    assert all(o["op"] == "unchanged" for o in reapplied.json()["outcomes"])
    timed = {**FORGE, "attempt_timeout_seconds": 12.0, "retry_delays_seconds": [2.0, 5.0]}
    assert hub.client.post("/api/config/apply", json={"version": 3, "forges": [timed]}).status_code == 200
    assert "attempt_timeout_seconds" not in hub.client.get("/api/config/export").json()["forges"][0]
    exported = hub.client.get("/api/config/export/full").json()
    assert (exported["forges"][0]["attempt_timeout_seconds"], exported["forges"][0]["retry_delays_seconds"]) == (
        12.0,
        [2.0, 5.0],
    )
    again = hub.client.post("/api/config/apply", json=exported)
    assert all(o["op"] == "unchanged" for o in again.json()["outcomes"])

    sparse = hub.client.post("/api/config/apply", json={"version": 3, "forges": [FORGE]})
    assert all(o["op"] == "unchanged" for o in sparse.json()["outcomes"])

    no_retry = {**FORGE, "retry_delays_seconds": list[float]()}
    assert hub.client.post("/api/config/apply", json={"version": 3, "forges": [no_retry]}).status_code == 200
    assert hub.client.get("/api/forges/enterprise").json()["retry_delays_seconds"] == []

    cleared = {**FORGE, "attempt_timeout_seconds": None, "retry_delays_seconds": None}
    assert hub.client.post("/api/config/apply", json={"version": 3, "forges": [cleared]}).status_code == 200
    forge = hub.client.get("/api/forges/enterprise").json()
    assert (forge["attempt_timeout_seconds"], forge["retry_delays_seconds"]) == (None, None)


@pytest.mark.parametrize("delays", [[2.0, 5.0], []])
def test_v3_applying_a_full_export_creates_a_forge_with_its_call_timing(tmp_path: Path, delays: list[float]) -> None:
    (tmp_path / "source").mkdir()
    (tmp_path / "restored").mkdir()
    source = build_hub(tmp_path / "source", repositories=(), link=False)
    timed = {**FORGE, "attempt_timeout_seconds": 12.0, "retry_delays_seconds": delays}
    assert source.client.post("/api/config/apply", json={"version": 3, "forges": [timed]}).status_code == 200
    exported = source.client.get("/api/config/export/full").json()

    restored = build_hub(tmp_path / "restored", repositories=(), link=False)
    applied = restored.client.post("/api/config/apply", json={"version": 3, "forges": exported["forges"]})

    assert applied.status_code == 200, applied.text
    read = restored.client.get("/api/forges/enterprise").json()
    assert (read["attempt_timeout_seconds"], read["retry_delays_seconds"]) == (12.0, delays)


def test_v3_an_out_of_range_forge_call_timing_is_refused(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, repositories=(), link=False)

    refused = hub.client.post(
        "/api/config/apply", json={"version": 3, "forges": [{**FORGE, "retry_delays_seconds": [-1.0]}]}
    )

    assert refused.status_code == 422, refused.text
    assert hub.default_adapter(IReadForgeRepository).list_all(include_retired=True) == []


def test_v3_refusals_are_located_and_atomic(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, repositories=(), link=False)
    assert hub.client.post("/api/secrets", json={"name": "gh", "value": "v"}).status_code == 201
    base = {"version": 3, "forges": [FORGE], "credentials": [CREDENTIAL], "repositories": [REPO]}
    missing = hub.client.post("/api/config/apply", json={**base, "repositories": [{**REPO, "forge": "unknown"}]})
    assert missing.status_code == 422
    assert missing.json()["type"] == "urn:blizzard:problem:config-document-invalid"
    assert missing.json()["errors"][0]["loc"] == ["body", "repositories", 0, "forge"]
    assert hub.default_adapter(IReadForgeRepository).list_all(include_retired=True) == []
    assert hub.client.post("/api/config/apply", json=base).status_code == 200
    wrong_kind = hub.client.post("/api/config/apply", json={"version": 3, "forges": [{**FORGE, "kind": "other"}]})
    assert wrong_kind.status_code == 422
    assert wrong_kind.json()["type"] == "urn:blizzard:problem:config-document-invalid"
    assert wrong_kind.json()["errors"][0]["type"] == "forge_kind_immutable"
    forbidden = hub.client.post(
        "/api/config/apply",
        json={"version": 3, "repositories": [{**REPO, "forge_api_url": "https://api.example.test"}]},
    )
    assert forbidden.status_code == 422
    schema = hub.client.get("/api/config/schema/forges?version=3")
    assert schema.status_code == 200, schema.text
    assert hub.client.get("/api/config/schema/forges").json() == schema.json()


def test_v3_forge_edits_enable_and_former_slug_refusal(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, repositories=(), link=False)
    assert hub.client.post("/api/config/apply", json={"version": 3, "forges": [FORGE]}).status_code == 200
    renamed = hub.client.patch("/api/forges/enterprise", headers={"If-Match": "1"}, json={"slug": "new-enterprise"})
    assert renamed.status_code == 200, renamed.text
    former = hub.client.post("/api/config/apply", json={"version": 3, "forges": [FORGE]})
    assert former.status_code == 422
    assert former.json()["type"] == "urn:blizzard:problem:config-document-invalid"
    assert former.json()["errors"][0]["loc"] == ["body", "forges", 0, "slug"]
    edited = hub.client.post(
        "/api/config/apply",
        json={"version": 3, "forges": [{**FORGE, "slug": "new-enterprise", "api_base": "https://new.example.test"}]},
    )
    assert edited.status_code == 200, edited.text
    assert [(o["kind"], o["op"]) for o in edited.json()["outcomes"]] == [("forge", "edit")]
    unchanged = hub.client.post(
        "/api/config/apply",
        json={"version": 3, "forges": [{**FORGE, "slug": "new-enterprise", "api_base": "https://new.example.test"}]},
    )
    assert unchanged.json()["outcomes"][0]["op"] == "unchanged"


def test_v3_can_enable_a_declared_retired_forge_before_references(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, repositories=(), link=False)
    assert hub.client.post("/api/secrets", json={"name": "gh", "value": "v"}).status_code == 201
    assert hub.client.post("/api/config/apply", json={"version": 3, "forges": [FORGE]}).status_code == 200
    assert hub.client.post("/api/forges/enterprise/retire", headers={"If-Match": "1"}).status_code == 200
    applied = hub.client.post(
        "/api/config/apply", json={"version": 3, "forges": [FORGE], "credentials": [CREDENTIAL], "repositories": [REPO]}
    )
    assert applied.status_code == 200, applied.text
    assert [(o["kind"], o["op"]) for o in applied.json()["outcomes"]] == [
        ("forge", "enable"),
        ("credential", "create"),
        ("repository", "create"),
    ]


@pytest.mark.parametrize("version", [1, 2, None, 4, "3"])
def test_a_document_of_any_version_but_3_is_refused_naming_it(tmp_path: Path, version: object) -> None:
    hub = build_hub(tmp_path, repositories=(), link=False)
    document: dict[str, object] = {"forges": [FORGE]}
    if version is not None:
        document["version"] = version
    refused = hub.client.post("/api/config/apply", json=document)
    assert refused.status_code == 422, refused.text
    assert refused.json()["type"] == "urn:blizzard:problem:config-document-invalid"
    (detail,) = refused.json()["errors"]
    assert detail["loc"] == ["body", "version"]
    assert detail["type"] == "config_version_retired"
    assert "version 3" in detail["msg"]
    assert hub.default_adapter(IReadForgeRepository).list_all(include_retired=True) == []


@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize("path", ["/api/config/export", "/api/config/schema/repositories"])
def test_an_older_version_of_the_export_and_a_schema_is_refused_naming_version_3(
    tmp_path: Path, path: str, version: int
) -> None:
    hub = build_hub(tmp_path, repositories=(), link=False)
    refused = hub.client.get(path, params={"version": version})
    declared = path.replace("repositories", "{kind}")
    spec = app_spec(hub.client)
    assert declared_refusal_mismatches(spec, refused, "get", declared, 422, ConfigDocumentInvalidProblem) == []
    assert refused.json()["type"] == CONFIG_DOCUMENT_INVALID
    (detail,) = refused.json()["errors"]
    assert (detail["loc"], detail["type"]) == (["query", "version"], "config_version_retired")
    assert "version 3" in detail["msg"]


def test_the_export_and_each_schema_answer_version_3_by_default(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, repositories=(), link=False)
    assert hub.client.get("/api/config/export").json()["version"] == 3
    repositories = hub.client.get("/api/config/schema/repositories").json()
    assert {"forge", "credential"} <= repositories["properties"].keys()
    assert not {"forge_api_url", "secret_name"} & repositories["properties"].keys()
    sources = hub.client.get("/api/config/schema/work-sources").json()
    assert {"forge", "credential"} <= sources["properties"].keys()
    assert not {"api_base", "secret"} & sources["properties"].keys()


def test_repository_allow_no_ci_round_trip_and_sparse_edits(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, repositories=(), link=False)
    assert hub.client.post("/api/secrets", json={"name": "gh", "value": "v"}).status_code == 201
    document = {
        "version": 3,
        "forges": [FORGE],
        "credentials": [CREDENTIAL],
        "repositories": [{**REPO, "allow_no_ci": True}],
    }
    assert hub.client.post("/api/config/apply", json=document).status_code == 200
    assert hub.client.get("/api/repositories/code").json()["allow_no_ci"] is True
    assert hub.client.get("/api/config/export").json()["repositories"][0]["allow_no_ci"] is True
    assert hub.client.post("/api/config/apply", json={**document, "repositories": [REPO]}).status_code == 200
    assert hub.client.get("/api/repositories/code").json()["allow_no_ci"] is True
    assert hub.client.patch("/api/repositories/code", json={"allow_no_ci": None}).status_code == 422
    assert (
        hub.client.post(
            "/api/config/apply", json={**document, "repositories": [{**REPO, "allow_no_ci": None}]}
        ).status_code
        == 422
    )
    changed = hub.client.patch("/api/repositories/code", json={"allow_no_ci": False})
    assert changed.status_code == 200 and changed.json()["allow_no_ci"] is False
    assert hub.client.post("/api/config/apply", json=document).status_code == 200
    assert hub.client.get("/api/repositories/code").json()["allow_no_ci"] is True
    explicit_false = {**document, "repositories": [{**REPO, "allow_no_ci": False}]}
    assert hub.client.post("/api/config/apply", json=explicit_false).status_code == 200
    assert hub.client.get("/api/repositories/code").json()["allow_no_ci"] is False


def test_repository_create_defaults_strict_and_rejects_null(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, repositories=(), link=False)
    assert hub.client.post("/api/secrets", json={"name": "gh", "value": "v"}).status_code == 201
    assert hub.client.post("/api/forges", json=FORGE).status_code == 201
    assert hub.client.post("/api/credentials", json=CREDENTIAL).status_code == 201
    refused = hub.client.post("/api/repositories", json={**REPO, "allow_no_ci": None})
    assert refused.status_code == 422
    created = hub.client.post("/api/repositories", json=REPO)
    assert created.status_code == 201, created.text
    assert created.json()["allow_no_ci"] is False


def test_v3_round_trips_the_rate_reserve_and_refuses_a_broken_pair(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, repositories=(), link=False)
    reserved = {**FORGE, "rate_reserve_watching_pct": 30, "rate_reserve_sweeping_pct": 60}
    assert hub.client.post("/api/config/apply", json={"version": 3, "forges": [reserved]}).status_code == 200
    exported = hub.client.get("/api/config/export").json()
    assert exported["forges"] == [{**reserved, "name": "enterprise", "web_base": None}]
    again = hub.client.post("/api/config/apply", json=exported)
    assert all(o["op"] == "unchanged" for o in again.json()["outcomes"])

    refused = hub.client.post(
        "/api/config/apply", json={"version": 3, "forges": [{**FORGE, "rate_reserve_watching_pct": 70}]}
    )

    assert refused.status_code == 422, refused.text
    (error,) = refused.json()["errors"]
    assert error["loc"] == ["body", "forges", 0, "rate_reserve_sweeping_pct"]
    assert error["type"] == "rate_reserve_inverted"
    assert "rate_reserve_watching_pct" in error["msg"] and "rate_reserve_sweeping_pct" in error["msg"]
    assert hub.client.get("/api/config/export").json() == exported

    assert hub.client.post("/api/config/apply", json={"version": 3, "forges": [FORGE]}).status_code == 200
    assert hub.client.get("/api/config/export").json() == exported

    cleared = {**FORGE, "rate_reserve_watching_pct": None, "rate_reserve_sweeping_pct": None}
    assert hub.client.post("/api/config/apply", json={"version": 3, "forges": [cleared]}).status_code == 200
    (forge,) = hub.client.get("/api/config/export").json()["forges"]
    assert (forge["rate_reserve_watching_pct"], forge["rate_reserve_sweeping_pct"]) == (None, None)
