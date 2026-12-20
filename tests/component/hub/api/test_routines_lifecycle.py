"""Routine routes — create, list, read, and edit (component tier).

Proves the HTTP surface end to end: a create/edit naming a graph with no enabled mint
422s naming it, a duplicate name is refused on create, a name change is refused on
edit naming the current one, and naming an unseen default scope mints it through the
same path ``POST /scopes`` uses — the ``tests/component/hub/api/test_graphs_lifecycle.py`` shape."""

from __future__ import annotations

from pathlib import Path
from typing import Any, TypedDict, Unpack

import pytest

from tests.support.scaffolding import HubHarness, build_hub, seed_session, seed_user
from winter_fleet.auth_core import Role

_GRAPH_A = """
name: alpha
entry: build
nodes:
  build:
    executor: runner
    prompt: do the work
    judgement:
      prompt: judge it
      choices:
        pass:
          description: it works
          to: done
"""

_GRAPH_B = """
name: beta
entry: build
nodes:
  build:
    executor: runner
    prompt: do the work
    judgement:
      prompt: judge it
      choices:
        pass:
          description: it works
          to: done
"""


def _mint_graph(hub: HubHarness, definition_yaml: str = _GRAPH_A) -> None:
    resp = hub.client.post("/api/graphs", json={"definition_yaml": definition_yaml})
    assert resp.status_code == 201, resp.text


class _RoutineBodyFields(TypedDict, total=False):
    slug: str
    name: str
    default_scope_slug: str
    default_model: list[str]
    default_effort: str | None
    default_harnesses: list[str]


def _create(hub: HubHarness, **overrides: Unpack[_RoutineBodyFields]) -> dict[str, Any]:
    body: dict[str, object] = {
        "slug": "nightly",
        "name": "nightly",
        "graph_name": "alpha",
        "default_scope_slug": "blizzard",
        "default_model": [],
        "default_effort": None,
    }
    body.update(overrides)
    resp = hub.client.post("/api/routines", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_create_mints_a_routine_carrying_an_rtn_prefixed_id(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _mint_graph(hub)

    body = _create(hub)

    assert body["routine_id"].startswith("rtn_")
    assert body["name"] == "nightly"
    assert body["graph_name"] == "alpha"
    assert body["default_scope_slug"] == "blizzard"


def test_create_mints_the_named_default_scope(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _mint_graph(hub)

    _create(hub, default_scope_slug="fresh-scope")

    resp = hub.client.get("/api/scopes/fresh-scope")
    assert resp.status_code == 200, resp.text


def test_create_mints_the_default_scope_with_a_blank_description(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _mint_graph(hub)

    _create(hub, default_scope_slug="fresh-scope")

    assert hub.client.get("/api/scopes/fresh-scope").json()["description"] == ""


def test_create_with_a_retired_default_scope_is_not_refused_and_the_scope_stays_retired(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _mint_graph(hub)
    hub.client.post("/api/scopes", json={"slug": "old-scope", "description": ""})
    hub.client.post("/api/scopes/old-scope/retire", json={"by": "operator"})

    body = _create(hub, default_scope_slug="old-scope")

    assert body["default_scope_slug"] == "old-scope"
    assert hub.client.get("/api/scopes/old-scope").json()["retired"] is True


def test_edit_to_a_retired_default_scope_is_not_refused_and_the_scope_stays_retired(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _mint_graph(hub)
    routine = _create(hub)
    hub.client.post("/api/scopes", json={"slug": "old-scope", "description": ""})
    hub.client.post("/api/scopes/old-scope/retire", json={"by": "operator"})

    resp = hub.client.patch(
        f"/api/routines/{routine['routine_id']}",
        json={"slug": "nightly", "name": "nightly", "graph_name": "alpha", "default_scope_slug": "old-scope"},
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["default_scope_slug"] == "old-scope"
    assert hub.client.get("/api/scopes/old-scope").json()["retired"] is True


def test_create_naming_an_existing_name_is_refused_rather_than_duplicating(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _mint_graph(hub)
    _create(hub)

    resp = hub.client.post(
        "/api/routines",
        json={"slug": "nightly", "name": "nightly", "graph_name": "alpha", "default_scope_slug": "blizzard"},
    )

    assert resp.status_code == 422, resp.text
    assert "nightly" in resp.json()["detail"]
    assert len(hub.client.get("/api/routines").json()) == 1


def test_two_routines_may_share_a_display_name_under_different_slugs(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _mint_graph(hub)
    base = {"slug": "Nightly", "name": "Nightly", "graph_name": "alpha", "default_scope_slug": "blizzard"}

    assert hub.client.post("/api/routines", json={**base, "slug": "one"}).status_code == 201
    assert hub.client.post("/api/routines", json={**base, "slug": "two"}).status_code == 201
    assert sorted(r["slug"] for r in hub.client.get("/api/routines").json()) == ["one", "two"]


def test_a_retired_routines_slug_still_refuses_a_create(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _mint_graph(hub)
    created = _create(hub)
    assert hub.client.post(f"/api/routines/{created['routine_id']}/retire", json={}).status_code == 202

    resp = hub.client.post(
        "/api/routines",
        json={"slug": "nightly", "name": "nightly", "graph_name": "alpha", "default_scope_slug": "blizzard"},
    )

    assert resp.status_code == 422, resp.text
    assert "nightly" in resp.json()["detail"]
    assert len(hub.client.get("/api/routines", params={"include_retired": "true"}).json()) == 1


@pytest.mark.parametrize("path", ["/api/routines", "/api/projects/default/routines"])
def test_create_without_a_slug_is_refused_at_the_slug(tmp_path: Path, path: str) -> None:
    hub = build_hub(tmp_path)
    _mint_graph(hub)

    for body in (
        {"graph_name": "alpha", "default_scope_slug": "fresh"},
        {"name": "by-name", "graph_name": "alpha", "default_scope_slug": "fresh"},
    ):
        resp = hub.client.post(path, json=body)

        assert resp.status_code == 422, resp.text
        assert resp.json()["detail"][0]["loc"] == ["body", "slug"]
    assert hub.client.get("/api/routines", params={"include_retired": "true"}).json() == []
    assert "fresh" not in [s["slug"] for s in hub.client.get("/api/scopes").json()]


def test_create_by_slug_alone_or_with_a_name_succeeds(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _mint_graph(hub)
    base = {"graph_name": "alpha", "default_scope_slug": "blizzard"}

    assert hub.client.post("/api/routines", json={**base, "slug": "by-slug"}).status_code == 201
    assert hub.client.post("/api/routines", json={**base, "slug": "both", "name": "Both"}).status_code == 201


def test_create_naming_an_unresolved_graph_is_refused_naming_it(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)

    resp = hub.client.post(
        "/api/routines",
        json={"slug": "nightly", "name": "nightly", "graph_name": "ghost", "default_scope_slug": "blizzard"},
    )

    assert resp.status_code == 422, resp.text
    assert "ghost" in resp.json()["detail"]


def test_create_rejects_a_malformed_default_scope_slug_naming_it(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _mint_graph(hub)

    resp = hub.client.post(
        "/api/routines",
        json={"slug": "nightly", "name": "nightly", "graph_name": "alpha", "default_scope_slug": "Not A Slug"},
    )

    assert resp.status_code == 422, resp.text
    assert "Not A Slug" in resp.json()["detail"]


def test_edit_naming_a_different_slug_is_refused_naming_the_current_one(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _mint_graph(hub)
    routine = _create(hub)

    resp = hub.client.patch(
        f"/api/routines/{routine['routine_id']}",
        json={"slug": "renamed", "graph_name": "alpha", "default_scope_slug": "blizzard"},
    )

    assert resp.status_code == 422, resp.text
    assert "nightly" in resp.json()["detail"]


def test_edit_changes_graph_default_scope_and_model_effort_defaults(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _mint_graph(hub, _GRAPH_A)
    _mint_graph(hub, _GRAPH_B)
    routine = _create(hub)

    resp = hub.client.patch(
        f"/api/routines/{routine['routine_id']}",
        json={
            "slug": "nightly",
            "name": "nightly",
            "graph_name": "beta",
            "default_scope_slug": "other-scope",
            "default_model": ["blizzard:advanced"],
            "default_effort": "high",
        },
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["graph_name"] == "beta"
    assert body["default_scope_slug"] == "other-scope"
    assert body["default_model"] == ["blizzard:advanced"]
    assert body["default_effort"] == "high"


def test_create_and_edit_carry_a_harnesses_default(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _mint_graph(hub, _GRAPH_A)
    _mint_graph(hub, _GRAPH_B)
    routine = _create(hub, default_harnesses=["claude_code"])
    assert routine["default_harnesses"] == ["claude_code"]

    resp = hub.client.patch(
        f"/api/routines/{routine['routine_id']}",
        json={
            "slug": "nightly",
            "name": "nightly",
            "graph_name": "beta",
            "default_scope_slug": "blizzard",
            "default_harnesses": ["codex"],
        },
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["default_harnesses"] == ["codex"]


def test_create_with_a_duplicate_harnesses_entry_is_422(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _mint_graph(hub)

    resp = hub.client.post(
        "/api/routines",
        json={
            "slug": "nightly",
            "name": "nightly",
            "graph_name": "alpha",
            "default_scope_slug": "blizzard",
            "default_harnesses": ["claude_code", "claude_code"],
        },
    )

    assert resp.status_code == 422, resp.text


def test_edit_naming_an_unresolved_graph_is_refused_naming_it(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _mint_graph(hub)
    routine = _create(hub)

    resp = hub.client.patch(
        f"/api/routines/{routine['routine_id']}",
        json={"slug": "nightly", "name": "nightly", "graph_name": "ghost", "default_scope_slug": "blizzard"},
    )

    assert resp.status_code == 422, resp.text
    assert "ghost" in resp.json()["detail"]


def test_edit_unknown_routine_is_404(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    resp = hub.client.patch(
        "/api/routines/rtn_ghost",
        json={"slug": "x", "name": "x", "graph_name": "alpha", "default_scope_slug": "blizzard"},
    )
    assert resp.status_code == 404


def test_get_unknown_routine_is_404(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    resp = hub.client.get("/api/routines/rtn_ghost")
    assert resp.status_code == 404


def test_show_returns_the_whole_record(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _mint_graph(hub)
    created = _create(hub, default_model=["basic"], default_effort="low")

    resp = hub.client.get(f"/api/routines/{created['routine_id']}")

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["name"] == "nightly"
    assert body["graph_name"] == "alpha"
    assert body["default_scope_slug"] == "blizzard"
    assert body["default_model"] == ["basic"]
    assert body["default_effort"] == "low"


def test_list_returns_every_routine(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _mint_graph(hub)
    _create(hub, slug="a", name="a")
    _create(hub, slug="b", name="b")

    names = {row["name"] for row in hub.client.get("/api/routines").json()}

    assert names == {"a", "b"}


# --- The routine_scopes join sub-resource -----------------------------


def _mint_scope(hub: HubHarness, slug: str) -> None:
    resp = hub.client.post("/api/scopes", json={"slug": slug, "description": ""})
    assert resp.status_code == 201, resp.text


def test_get_scopes_starts_with_only_the_default(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _mint_graph(hub)
    routine = _create(hub)

    resp = hub.client.get(f"/api/routines/{routine['routine_id']}/scopes")

    assert resp.status_code == 200, resp.text
    assert resp.json() == ["blizzard"]


def test_get_scopes_unknown_routine_is_404(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    resp = hub.client.get("/api/routines/rtn_ghost/scopes")
    assert resp.status_code == 404


def test_link_adds_an_existing_scope_to_the_set(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _mint_graph(hub)
    routine = _create(hub)
    _mint_scope(hub, "extra")

    resp = hub.client.put(f"/api/routines/{routine['routine_id']}/scopes/extra")

    assert resp.status_code == 204, resp.text
    assert hub.client.get(f"/api/routines/{routine['routine_id']}/scopes").json() == ["blizzard", "extra"]


def test_link_is_idempotent(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _mint_graph(hub)
    routine = _create(hub)
    _mint_scope(hub, "extra")

    hub.client.put(f"/api/routines/{routine['routine_id']}/scopes/extra")
    resp = hub.client.put(f"/api/routines/{routine['routine_id']}/scopes/extra")

    assert resp.status_code == 204, resp.text
    assert hub.client.get(f"/api/routines/{routine['routine_id']}/scopes").json() == ["blizzard", "extra"]


def test_link_unknown_routine_is_404(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _mint_scope(hub, "extra")

    resp = hub.client.put("/api/routines/rtn_ghost/scopes/extra")

    assert resp.status_code == 404


def test_link_an_unknown_scope_is_404_rather_than_minted(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _mint_graph(hub)
    routine = _create(hub)

    resp = hub.client.put(f"/api/routines/{routine['routine_id']}/scopes/never-minted")

    assert resp.status_code == 404, resp.text
    assert hub.client.get("/api/scopes/never-minted").status_code == 404


def test_link_a_malformed_scope_slug_is_422(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _mint_graph(hub)
    routine = _create(hub)

    resp = hub.client.put(f"/api/routines/{routine['routine_id']}/scopes/Not A Slug")

    assert resp.status_code == 422, resp.text


def test_unlink_removes_a_non_default_scope(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _mint_graph(hub)
    routine = _create(hub)
    _mint_scope(hub, "extra")
    hub.client.put(f"/api/routines/{routine['routine_id']}/scopes/extra")

    resp = hub.client.delete(f"/api/routines/{routine['routine_id']}/scopes/extra")

    assert resp.status_code == 204, resp.text
    assert hub.client.get(f"/api/routines/{routine['routine_id']}/scopes").json() == ["blizzard"]


def test_unlink_is_idempotent(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _mint_graph(hub)
    routine = _create(hub)
    _mint_scope(hub, "extra")

    resp = hub.client.delete(f"/api/routines/{routine['routine_id']}/scopes/extra")

    assert resp.status_code == 204, resp.text


def test_unlink_the_default_scope_is_refused(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _mint_graph(hub)
    routine = _create(hub)

    resp = hub.client.delete(f"/api/routines/{routine['routine_id']}/scopes/blizzard")

    assert resp.status_code == 422, resp.text
    assert "blizzard" in resp.json()["detail"]
    assert hub.client.get(f"/api/routines/{routine['routine_id']}/scopes").json() == ["blizzard"]


def test_unlink_unknown_routine_is_404(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _mint_scope(hub, "extra")

    resp = hub.client.delete("/api/routines/rtn_ghost/scopes/extra")

    assert resp.status_code == 404


def test_unlink_an_unknown_scope_is_404(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _mint_graph(hub)
    routine = _create(hub)

    resp = hub.client.delete(f"/api/routines/{routine['routine_id']}/scopes/never-minted")

    assert resp.status_code == 404


def test_unlink_a_malformed_scope_slug_is_422(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _mint_graph(hub)
    routine = _create(hub)

    resp = hub.client.delete(f"/api/routines/{routine['routine_id']}/scopes/Not A Slug")

    assert resp.status_code == 422, resp.text


def _cookie(token: str) -> dict[str, str]:
    return {"Cookie": f"bz_session={token}"}


def test_guest_reads_scopes_but_is_refused_link_and_unlink(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auth_mode="oauth")
    admin = seed_user(hub, username="root", role=Role.SUPERUSER)
    admin_token = seed_session(hub, admin)
    graph_resp = hub.client.post("/api/graphs", json={"definition_yaml": _GRAPH_A}, headers=_cookie(admin_token))
    assert graph_resp.status_code == 201, graph_resp.text
    routine_id = hub.client.post(
        "/api/routines",
        json={
            "slug": "nightly",
            "name": "nightly",
            "graph_name": "alpha",
            "default_scope_slug": "blizzard",
            "default_model": [],
            "default_effort": None,
        },
        headers=_cookie(admin_token),
    ).json()["routine_id"]
    guest = seed_user(hub, username="reader", role=Role.GUEST)
    guest_token = seed_session(hub, guest)

    read_resp = hub.client.get(f"/api/routines/{routine_id}/scopes", headers=_cookie(guest_token))
    assert read_resp.status_code == 200, read_resp.text

    link_resp = hub.client.put(f"/api/routines/{routine_id}/scopes/blizzard", headers=_cookie(guest_token))
    assert link_resp.status_code == 403, link_resp.text

    unlink_resp = hub.client.delete(f"/api/routines/{routine_id}/scopes/blizzard", headers=_cookie(guest_token))
    assert unlink_resp.status_code == 403, unlink_resp.text
