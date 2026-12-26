"""A version-3 configuration document (component tier, wired hub app): it declares credentials and names one on each
work source and repository, applies in one unit, exports back to itself, and serves its own schemas;
each refusal of a credential entry or of a referrer naming one leaves the store unchanged."""

from __future__ import annotations

import itertools
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from tests.support.scaffolding import HubHarness, build_hub, hub_scoped
from winter_fleet.hub.store import schema as s
from winter_fleet.wire.config import (
    CONFIG_DOCUMENT_INVALID,
    ConfigDocumentV3,
    CredentialEntry,
    ForgeEntry,
    RepositoryEntryV3,
)

_FORGE = {
    "slug": "enterprise",
    "name": "enterprise",
    "kind": "github",
    "api_base": "https://api.enterprise.test",
    "web_base": None,
    "rate_reserve_watching_pct": None,
    "rate_reserve_sweeping_pct": None,
    "attempt_timeout_seconds": None,
    "retry_delays_seconds": None,
}
_OTHER = {"slug": "other", "name": "other", "kind": "github", "api_base": "https://api.other.test"}
_CREDENTIAL = {
    "slug": "deploy",
    "name": "deploy",
    "forge": "enterprise",
    "binding": "github.token",
    "secret": "gh",
    "settings": {"variant": "classic"},
}
_REPO = {
    "slug": "code",
    "name": "code",
    "forge": "enterprise",
    "owner": "acme",
    "repo": "code",
    "base_branch": "main",
    "credential": "deploy",
    "landing_policy": "merge-on-checks",
    "history": "any",
    "allow_no_ci": False,
    "park_timeout_hours": None,
    "no_ci_grace_seconds": None,
}
_SOURCE = {
    "slug": "issues",
    "name": "issues",
    "provider": "github",
    "locator": "acme/code",
    "forge": "enterprise",
    "annotate": False,
    "credential": "deploy",
}


@pytest.fixture
def hub(tmp_path: Path) -> HubHarness:
    harness = build_hub(tmp_path, repositories=(), link=False)
    for name in ("gh", "ops"):
        assert harness.client.post("/api/secrets", json={"name": name, "value": "v"}).status_code == 201
    return harness


def _apply(hub: HubHarness, sections: dict[str, Any], *, dry_run: bool = False) -> Any:
    return hub.client.post("/api/config/apply", params={"dry_run": dry_run}, json={"version": 3, **sections})


def _document() -> dict[str, Any]:
    return {
        "forges": [_FORGE],
        "secrets": ["gh", "ops"],
        "credentials": [_CREDENTIAL],
        "work_sources": [_SOURCE],
        "repositories": [_REPO],
    }


def _change_rows(hub: HubHarness) -> list[tuple[str, str, str | None]]:
    with hub.engine.connect() as conn:
        rows = conn.execute(
            hub_scoped(
                sa.select(s.config_changes.c.record_kind, s.config_changes.c.op, s.config_changes.c.apply_id).order_by(
                    s.config_changes.c.id
                )
            )
        ).all()
    return [(row.record_kind, row.op, row.apply_id) for row in rows]


def _credential(hub: HubHarness, slug: str = "deploy") -> dict[str, Any]:
    response = hub.client.get(f"/api/credentials/{slug}")
    assert response.status_code == 200, response.text
    return response.json()


def test_a_document_declaring_a_credential_and_its_referrers_applies_in_one_unit(hub: HubHarness) -> None:
    applied = _apply(hub, _document())

    assert applied.status_code == 200, applied.text
    body = applied.json()
    assert [(o["kind"], o["op"]) for o in body["outcomes"]] == [
        ("forge", "create"),
        ("credential", "create"),
        ("work_source", "create"),
        ("repository", "create"),
    ]
    rows = [row for row in _change_rows(hub) if row[2] is not None]
    assert {apply_id for _, _, apply_id in rows} == {body["apply_id"]}
    assert sorted(kind for kind, _, _ in rows) == ["credential", "forge", "repository", "work_source"]
    credential = _credential(hub)
    assert (credential["forge_slug"], credential["authority"], credential["settings"]) == (
        "enterprise",
        "secret/gh",
        {"variant": "classic"},
    )
    repository = hub.client.get("/api/repositories/code").json()
    source = hub.client.get("/api/work-sources/issues").json()
    assert repository["credential_id"] == source["credential_id"] == credential["credential_id"]
    assert repository["credential_slug"] == source["credential_slug"] == "deploy"
    assert {(r["kind"], r["label"]) for r in credential["referrers"]} == {
        ("repository", "code"),
        ("work_source", "issues"),
    }


def test_the_version_3_export_is_the_document_and_reapplies_unchanged(hub: HubHarness) -> None:
    assert _apply(hub, _document()).status_code == 200

    exported = hub.client.get("/api/config/export/full", params={"version": 3})

    assert exported.status_code == 200, exported.text
    document = exported.json()
    assert document["version"] == 3
    for section, entries in _document().items():
        assert document[section] == entries, section
    again = _apply(hub, {k: v for k, v in document.items() if k != "version"})
    assert again.status_code == 200, again.text
    assert {o["op"] for o in again.json()["outcomes"]} == {"unchanged"}


def test_legacy_export_and_lossless_export(hub: HubHarness) -> None:
    document = _document()
    document["repositories"] = [{**_REPO, "history": "linear", "no_ci_grace_seconds": 30}]
    assert _apply(hub, document).status_code == 200

    old = hub.client.get("/api/config/export", params={"version": 3})
    assert old.status_code == 200, old.text
    ConfigDocumentV3.model_validate(old.json())
    assert set(old.json()) == set(ConfigDocumentV3.model_fields)
    assert set(old.json()["repositories"][0]) == set(RepositoryEntryV3.model_fields)
    assert "history" not in old.json()["repositories"][0]
    assert "no_ci_grace_seconds" not in old.json()["repositories"][0]
    assert set(old.json()["forges"][0]) == set(ForgeEntry.model_fields)

    full = hub.client.get("/api/config/export/full", params={"version": 3})
    assert full.status_code == 200, full.text
    assert full.json()["repositories"][0]["history"] == "linear"
    assert full.json()["repositories"][0]["no_ci_grace_seconds"] == 30
    again = hub.client.post("/api/config/apply", json=full.json())
    assert again.status_code == 200, again.text
    assert all(outcome["op"] == "unchanged" for outcome in again.json()["outcomes"])

    cleared = _apply(hub, {**document, "repositories": [{**_REPO, "history": "linear", "no_ci_grace_seconds": None}]})
    assert cleared.status_code == 200, cleared.text
    exported = hub.client.get("/api/config/export/full").json()["repositories"][0]
    assert (exported["no_ci_grace_seconds"], exported["history"]) == (None, "linear")


def test_a_source_s_hold_and_timeout_round_trip_both_exports_and_clear_back_to_unset(hub: HubHarness) -> None:
    plain = {**_SOURCE, "slug": "plain", "locator": "acme/plain"}
    document = {
        **_document(),
        "work_sources": [{**_SOURCE, "held_for_seconds": 0, "timeout_seconds": 2.5}, plain],
    }
    assert _apply(hub, document).status_code == 200

    for route in ("/api/config/export", "/api/config/export/full"):
        exported = hub.client.get(route, params={"version": 3})
        assert exported.status_code == 200, exported.text
        sources = {entry["slug"]: entry for entry in exported.json()["work_sources"]}
        assert (sources["issues"]["held_for_seconds"], sources["issues"]["timeout_seconds"]) == (0, 2.5), route
        assert sources["plain"] == plain, route
        again = hub.client.post("/api/config/apply", json=exported.json())
        assert again.status_code == 200, again.text
        assert {outcome["op"] for outcome in again.json()["outcomes"]} == {"unchanged"}, route

    cleared = {**_SOURCE, "held_for_seconds": None, "timeout_seconds": None}
    assert _apply(hub, {**document, "work_sources": [cleared, plain]}).status_code == 200
    source = hub.client.get("/api/work-sources/issues").json()
    assert (source["held_for_seconds"], source["timeout_seconds"]) == (None, None)
    exported = hub.client.get("/api/config/export/full").json()["work_sources"]
    assert {entry["slug"]: entry for entry in exported}["issues"] == _SOURCE


def test_a_source_s_hold_and_timeout_are_set_and_cleared_over_the_record_api(hub: HubHarness) -> None:
    assert _apply(hub, _document()).status_code == 200

    patched = hub.client.patch("/api/work-sources/issues", json={"held_for_seconds": 0, "timeout_seconds": 4})
    assert patched.status_code == 200, patched.text
    assert (patched.json()["held_for_seconds"], patched.json()["timeout_seconds"]) == (0, 4.0)
    refused = hub.client.patch("/api/work-sources/issues", json={"timeout_seconds": 0})
    assert refused.status_code == 422, refused.text
    for unbounded in ("1e999", "Infinity", "NaN"):
        body = f'{{"timeout_seconds": {unbounded}}}'
        headers = {"Content-Type": "application/json"}
        refused = hub.client.patch("/api/work-sources/issues", content=body, headers=headers)
        assert refused.status_code == 422, (unbounded, refused.text)
    cleared = hub.client.patch("/api/work-sources/issues", json={"held_for_seconds": None, "timeout_seconds": None})
    assert cleared.status_code == 200, cleared.text
    assert (cleared.json()["held_for_seconds"], cleared.json()["timeout_seconds"]) == (None, None)


def test_sparse_repository_apply_preserves_omitted_fields(hub: HubHarness) -> None:
    schemas = hub.client.get("/openapi.json").json()["components"]["schemas"]
    assert schemas["ConfigDocumentV3"]["required"] == ["version"]
    assert "name" not in schemas["RepositoryEntryV3"]["required"]
    assert schemas["ConfigDocumentV3WithHistory"]["required"] == ["version"]
    assert "history" not in schemas["RepositoryEntryV3WithHistory"]["required"]
    # `omitted` is written only on a partial export.
    for name, optional in (("ConfigDocumentV3Export", {"omitted"}), ("RepositoryEntryV3Export", set[str]())):
        assert set(schemas[name]["required"]) == set(schemas[name]["properties"]) - optional
    assert _apply(hub, {**_document(), "repositories": [{**_REPO, "history": "linear"}]}).status_code == 200
    sparse = {key: value for key, value in _REPO.items() if key not in {"name", "history", "allow_no_ci"}}
    assert _apply(hub, {"repositories": [sparse]}).status_code == 200
    exported = hub.client.get("/api/config/export/full").json()["repositories"][0]
    assert (exported["name"], exported["history"], exported["allow_no_ci"]) == ("code", "linear", False)


def test_an_app_installation_credential_entry_round_trips_through_export(hub: HubHarness) -> None:
    app = {
        "slug": "app",
        "name": "app",
        "forge": "enterprise",
        "binding": "github.app-installation",
        "secret": "ops",
        "settings": {"app_id": 12, "installation_id": 34},
    }
    document = {**_document(), "credentials": [app, _CREDENTIAL]}
    assert _apply(hub, document).status_code == 200

    exported = hub.client.get("/api/config/export", params={"version": 3}).json()

    assert exported["credentials"] == document["credentials"]
    assert _credential(hub, "app")["authority"] == "app/12/installation/34"
    again = _apply(hub, {k: v for k, v in exported.items() if k != "version"})
    assert again.status_code == 200, again.text
    assert {o["op"] for o in again.json()["outcomes"]} == {"unchanged"}


def test_a_dry_run_writes_nothing_and_answers_the_outcomes_of_the_apply(hub: HubHarness) -> None:
    before = _change_rows(hub)
    dry = _apply(hub, _document(), dry_run=True)

    assert dry.status_code == 200, dry.text
    assert _change_rows(hub) == before
    real = _apply(hub, _document())

    def shown(response: Any) -> list[tuple[str, str, str, list[str]]]:
        return [(o["kind"], o["key"], o["op"], [d["field"] for d in o["diff"]]) for o in response.json()["outcomes"]]

    assert shown(dry) == shown(real)


@pytest.mark.parametrize("section", ["repositories", "work_sources"])
def test_a_referrer_naming_a_credential_of_another_forge_is_refused_and_nothing_is_written(
    hub: HubHarness, section: str
) -> None:
    other = {**_CREDENTIAL, "slug": "elsewhere", "name": "elsewhere", "forge": "other"}
    entry = {**(_REPO if section == "repositories" else _SOURCE), "credential": "elsewhere"}
    document = {"forges": [_FORGE, _OTHER], "credentials": [_CREDENTIAL, other], section: [entry]}
    before = _change_rows(hub)

    for dry_run in (True, False):
        refused = _apply(hub, document, dry_run=dry_run)

        assert refused.status_code == 422, refused.text
        (detail,) = refused.json()["errors"]
        assert (detail["loc"], detail["type"]) == (["body", section, 0, "credential"], "credential_forge_mismatch")
    assert _change_rows(hub) == before


def test_a_referrer_naming_an_unknown_credential_is_refused_at_its_credential(hub: HubHarness) -> None:
    refused = _apply(hub, {"forges": [_FORGE], "repositories": [{**_REPO, "credential": "nope"}]})

    assert refused.status_code == 422, refused.text
    (detail,) = refused.json()["errors"]
    assert (detail["loc"], detail["type"]) == (["body", "repositories", 0, "credential"], "credential_unavailable")


@pytest.mark.parametrize(
    ("section", "stray"), [("repositories", {"secret_name": "gh"}), ("work_sources", {"secret": "gh"})]
)
def test_a_version_3_referrer_with_an_old_secret_field_is_an_invalid_document(
    hub: HubHarness, section: str, stray: dict[str, str]
) -> None:
    entry = {**(_REPO if section == "repositories" else _SOURCE), **stray}
    before = _change_rows(hub)

    refused = _apply(hub, {"forges": [_FORGE], "credentials": [_CREDENTIAL], section: [entry]})

    assert refused.status_code == 422
    assert refused.json()["type"] == CONFIG_DOCUMENT_INVALID
    (detail,) = refused.json()["errors"]
    assert detail["loc"] == ["body", section, 0, next(iter(stray))]
    assert _change_rows(hub) == before


@pytest.mark.parametrize(("field", "value"), [("forge", "other"), ("binding", "github.app")])
def test_a_credential_entry_changing_its_forge_or_binding_is_refused(hub: HubHarness, field: str, value: str) -> None:
    assert _apply(hub, {"forges": [_FORGE, _OTHER], "credentials": [_CREDENTIAL]}).status_code == 200
    before = _change_rows(hub)

    refused = _apply(hub, {"credentials": [{**_CREDENTIAL, field: value}]})

    assert refused.status_code == 422, refused.text
    (detail,) = refused.json()["errors"]
    assert (detail["loc"], detail["type"]) == (["body", "credentials", 0, field], "credential_binding_immutable")
    assert _change_rows(hub) == before


def test_a_credential_entry_moving_its_secret_writes_only_the_credential(hub: HubHarness) -> None:
    assert _apply(hub, _document()).status_code == 200
    revision = hub.client.get("/api/repositories/code").json()["revision"]
    stated = _apply(hub, {"credentials": [{**_CREDENTIAL, "secret": "ops"}], "repositories": [_REPO]})

    assert stated.status_code == 200, stated.text
    assert [(o["kind"], o["op"]) for o in stated.json()["outcomes"]] == [
        ("credential", "edit"),
        ("repository", "unchanged"),
    ]
    credential = _credential(hub)
    assert credential["authority"] == "secret/ops"
    repository = hub.client.get("/api/repositories/code").json()
    assert (repository["credential_id"], repository["revision"]) == (credential["credential_id"], revision)
    assert hub.client.get("/api/work-sources/issues").json()["credential_id"] == credential["credential_id"]
    exported = hub.client.get("/api/config/export", params={"version": 3}).json()
    again = _apply(hub, {k: v for k, v in exported.items() if k != "version"})
    assert {o["op"] for o in again.json()["outcomes"]} == {"unchanged"}


def test_a_credential_secret_move_reaches_a_declared_work_source_that_names_no_credential(hub: HubHarness) -> None:
    assert _apply(hub, _document()).status_code == 200
    source = {k: v for k, v in _SOURCE.items() if k != "credential"}

    stated = _apply(hub, {"credentials": [{**_CREDENTIAL, "secret": "ops"}], "work_sources": [source]})

    assert stated.status_code == 200, stated.text
    moved = hub.client.get("/api/work-sources/issues").json()
    credential = _credential(hub)
    assert (credential["authority"], moved["credential_id"]) == ("secret/ops", credential["credential_id"])
    again = _apply(hub, {"work_sources": [{**source, "annotate": True}]})
    assert again.status_code == 200, again.text


def test_a_fine_grained_credential_entry_behind_a_merge_on_checks_repository_applies(hub: HubHarness) -> None:
    assert _apply(hub, _document()).status_code == 200
    fine = {**_CREDENTIAL, "settings": {"variant": "fine-grained"}}

    applied = _apply(hub, {"credentials": [fine]})

    assert applied.status_code == 200, applied.text


def test_a_credential_entry_taking_an_authority_another_credential_holds_is_refused_at_its_secret(
    hub: HubHarness,
) -> None:
    assert _apply(hub, {"forges": [_FORGE], "credentials": [_CREDENTIAL]}).status_code == 200

    refused = _apply(hub, {"credentials": [{**_CREDENTIAL, "slug": "twin", "name": "twin"}]})

    assert refused.status_code == 422, refused.text
    (detail,) = refused.json()["errors"]
    assert (detail["loc"], detail["type"]) == (["body", "credentials", 0, "secret"], "credential_authority_taken")


def test_the_credentials_schema_is_served_at_version_3_and_every_other_version_is_retired(hub: HubHarness) -> None:
    served = hub.client.get("/api/config/schema/credentials", params={"version": 3})
    assert served.status_code == 200
    assert served.json() == CredentialEntry.model_json_schema()
    assert "credential" in hub.client.get("/api/config/schema/repositories", params={"version": 3}).json()["required"]

    assert hub.client.get("/api/config/schema/credentials").json() == served.json()
    for path, version in itertools.product(("/api/config/schema/credentials", "/api/config/export"), (2, 4)):
        refused = hub.client.get(path, params={"version": version})
        assert refused.status_code == 422
        (detail,) = refused.json()["errors"]
        assert (detail["loc"], detail["type"]) == (["query", "version"], "config_version_retired")
