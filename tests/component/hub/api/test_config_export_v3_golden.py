"""The version-3 export's exact bytes (component tier, wired hub app): a store holding every version-3 section exports
JSON and YAML equal, byte for byte, to the goldens under ``tests/fixtures/config_export_v3``, and applies back
unchanged. ``BLIZZARD_CAPTURE_GOLDEN=1`` rewrites the goldens instead."""

from __future__ import annotations

import os
from pathlib import Path

from tests.support.packaged_graphs import packaged_default_yaml
from tests.support.scaffolding import HubHarness, build_hub
from winter_fleet.hub.documents import codec_for_path
from winter_fleet.hub.domain.graph.authoring import DefaultGraphService
from winter_fleet.hub.graphs import PACKAGED as PACKAGED_GRAPHS

_FIXTURES = Path(__file__).resolve().parents[3] / "fixtures" / "config_export_v3"
_JSON = _FIXTURES / "export.json"
_YAML = _FIXTURES / "export.yaml"
_CAPTURE = os.environ.get("BLIZZARD_CAPTURE_GOLDEN") == "1"


def _graph(hub: HubHarness) -> str:
    return (
        hub.default_adapter(DefaultGraphService)
        .ensure_default(PACKAGED_GRAPHS.default.doc, definition_yaml=packaged_default_yaml())
        .name
    )


def _seeded(tmp_path: Path) -> HubHarness:
    hub = build_hub(tmp_path, repositories=(), link=False)
    for name in ("gh", "ops"):
        assert hub.client.post("/api/secrets", json={"name": name, "value": "v"}).status_code == 201
    document = {
        "version": 3,
        "urgencies": [{"slug": "background", "name": "Background", "color": "blue", "emoji": "🌙"}],
        "settings": {"default_urgency": "background"},
        "forges": [
            {
                "slug": "enterprise",
                "kind": "github",
                "api_base": "https://api.enterprise.test",
                "rate_reserve_watching_pct": 30,
                "rate_reserve_sweeping_pct": 60,
            },
            {"slug": "internal", "kind": "github", "api_base": "https://api.internal.test", "web_base": None},
        ],
        "secrets": ["gh", "ops"],
        "credentials": [
            {"slug": "gh", "forge": "enterprise", "binding": "github.token", "secret": "gh"},
            {
                "slug": "ops",
                "name": "Ops",
                "forge": "internal",
                "binding": "github.token",
                "secret": "ops",
                "settings": {"variant": "fine-grained"},
            },
        ],
        "work_sources": [
            {"slug": "issues", "forge": "enterprise", "provider": "github", "locator": "acme/code", "credential": "gh"},
            {"slug": "public", "forge": "internal", "provider": "github", "locator": "acme/open", "credential": "ops"},
        ],
        "repositories": [
            {
                "slug": "code",
                "name": "Code",
                "forge": "enterprise",
                "owner": "acme",
                "repo": "code",
                "base_branch": "main",
                "credential": "gh",
                "landing_policy": "park",
                "allow_no_ci": True,
                "park_timeout_hours": 12,
            },
            {
                "slug": "tools",
                "forge": "internal",
                "owner": "acme",
                "repo": "tools",
                "base_branch": "main",
                "credential": "ops",
            },
        ],
        "projects": [
            {
                "slug": "fleet",
                "name": "Fleet",
                "description": "the fleet",
                "color": "teal",
                "sources": ["issues", "public"],
                "repositories": ["code", "tools"],
                "landing_order": ["tools", "code"],
                "repository_branches": {"code": "trunk"},
            }
        ],
        "scopes": [{"slug": "core", "description": "the core", "project": "fleet"}],
        "routines": [
            {
                "slug": "sweep",
                "graph_name": _graph(hub),
                "default_scope_slug": "core",
                "default_urgency": "background",
                "scopes": ["core"],
                "project": "fleet",
            }
        ],
        "cadences": [
            {
                "slug": "evening",
                "project": "fleet",
                "spacing": "10d",
                "chores": [{"key": "nightly", "routine": "sweep", "urgency": "background"}],
            }
        ],
    }
    applied = hub.client.post("/api/config/apply", json=document)
    assert applied.status_code == 200, applied.text
    return hub


def _pinned(path: Path, actual: bytes) -> None:
    if _CAPTURE:
        path.write_bytes(actual)
    assert actual == path.read_bytes()


def test_the_v3_export_is_byte_identical_to_its_golden(tmp_path: Path) -> None:
    hub = _seeded(tmp_path)

    exported = hub.client.get("/api/config/export")

    assert exported.status_code == 200, exported.text
    assert exported.content == hub.client.get("/api/config/export?version=3").content
    codec = codec_for_path("export.yaml")
    assert codec is not None
    _pinned(_JSON, exported.content)
    _pinned(_YAML, codec.encode(exported.json()))


def test_reapplying_the_v3_export_settles_unchanged(tmp_path: Path) -> None:
    hub = _seeded(tmp_path)
    before = hub.client.get("/api/config/changes").json()["total"]

    again = hub.client.post(
        "/api/config/apply", content=_JSON.read_bytes(), headers={"Content-Type": "application/json"}
    )

    assert again.status_code == 200, again.text
    assert {o["op"] for o in again.json()["outcomes"]} == {"unchanged"}
    assert hub.client.get("/api/config/changes").json()["total"] == before
