"""``POST /api/config/apply`` judged by the verb of each change: one missing verb writes nothing and every missing one is
listed, a record left unchanged needs none, and what is hidden from the applier answers as what does not exist
(component tier, wired hub app)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx2
import pytest

from tests.support.reach_seeds import builtin_role, seed_member_with, seed_role
from tests.support.scaffolding import HubHarness, build_hub, seed_session, seed_user
from winter_fleet.auth_core import Permission, Role
from winter_fleet.hub.config import AUTH_MODE_OAUTH

_GRAPH = """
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


def _repo(slug: str) -> dict[str, Any]:
    named = {"slug": slug, "forge": "github", "credential": "acme-gh"}
    return {**named, "owner": "acme", "repo": slug, "base_branch": "main"}


def _source(slug: str) -> dict[str, Any]:
    named = {"slug": slug, "forge": "github", "credential": "acme-gh"}
    return {**named, "provider": "github", "locator": f"acme/{slug}", "annotate": False}


def _routine(slug: str, **fields: Any) -> dict[str, Any]:
    return {"slug": slug, "graph_name": "alpha", "default_scope_slug": "all", **fields}


def _cadence(*, promote: bool, **fields: Any) -> dict[str, Any]:
    chores = [{"key": "a", "routine": "sweep", "promote": promote}]
    return {"slug": "nightly", "spacing": "1d", "chores": chores, "project": "winter", **fields}


_FORGE = {"slug": "github", "kind": "github", "api_base": "https://api.github.com"}
_CREDENTIAL = {"slug": "acme-gh", "forge": "github", "binding": "github.token", "secret": "acme-secret"}
#: Two projects, each linking repositories and a work source of its own.
_WORLD: dict[str, Any] = {
    "forges": [_FORGE],
    "credentials": [_CREDENTIAL],
    "work_sources": [_source("winter-issues"), _source("blizzard-issues")],
    "repositories": [_repo("winter-app"), _repo("winter-lib"), _repo("blizzard-app")],
    "projects": [
        {
            "slug": "winter",
            "name": "Winter",
            "sources": ["winter-issues"],
            "repositories": ["winter-app", "winter-lib"],
        },
        {"slug": "blizzard", "name": "Blizzard", "sources": ["blizzard-issues"], "repositories": ["blizzard-app"]},
    ],
    "scopes": [
        {"slug": "all", "description": "Everything", "project": "winter"},
        {"slug": "all", "description": "Everything", "project": "blizzard"},
    ],
}


class _World:
    def __init__(self, hub: HubHarness) -> None:
        self.hub = hub
        self.admin = {"Authorization": f"Bearer {seed_session(hub, seed_user(hub, username='ada', role=Role.ADMIN))}"}
        secret = {"name": "acme-secret", "value": "v"}
        assert hub.client.post("/api/secrets", json=secret, headers=self.admin).status_code == 201
        minted = hub.client.post("/api/graphs", json={"definition_yaml": _GRAPH}, headers=self.admin)
        assert minted.status_code == 201, minted.text
        applied = self.apply(self.admin, _WORLD)
        assert applied.status_code == 200, applied.text
        projects = hub.client.get("/api/projects", headers=self.admin).json()["projects"]
        self.projects = {project["slug"]: project["project_id"] for project in projects}

    def apply(self, headers: dict[str, str], document: dict[str, Any], *, dry_run: bool = False) -> httpx2.Response:
        params = {"dry_run": dry_run}
        return self.hub.client.post(
            "/api/config/apply", params=params, json={"version": 3, **document}, headers=headers
        )

    def member(self, name: str, grants: dict[str | None, list[Permission]]) -> dict[str, str]:
        """A member holding ``grants``: verbs by project slug, or ``None`` for across the tenant."""
        areas = {None if slug is None else self.projects[slug]: verbs for slug, verbs in grants.items()}
        return seed_member_with(self.hub, name, {area: seed_role(self.hub, verbs) for area, verbs in areas.items()})

    def export(self) -> dict[str, Any]:
        export = self.hub.client.get(
            "/api/config/export/complete", headers={**self.admin, "Accept": "application/json"}
        )
        assert export.status_code == 200, export.text
        return export.json()

    def refused(self, headers: dict[str, str], document: dict[str, Any]) -> list[tuple[str, str, str, str]]:
        """The ``section, key, verb, area`` of each verb an apply of ``document`` is refused for, having changed
        nothing; a dry run answers the same."""
        before = self.export()
        response = self.apply(headers, document)
        assert response.status_code == 403, response.text
        body = response.json()
        assert body["type"] == "urn:blizzard:problem:apply-verbs-needed"
        assert self.apply(headers, document, dry_run=True).json() == body
        assert self.export() == before
        return [(n["section"], n["key"], n["verb"], n["area"]) for n in body["needed"]]


@pytest.fixture
def world(tmp_path: Path) -> _World:
    return _World(build_hub(tmp_path, repositories=(), link=False, auth_mode=AUTH_MODE_OAUTH))


@pytest.fixture
def winter_only(world: _World) -> dict[str, str]:
    """A member who views ``winter`` and holds nothing else anywhere."""
    return world.member("winter-only", {"winter": [Permission.FLEET_VIEW]})


def test_a_file_changing_a_credential_and_a_routine_needs_both_verbs(world: _World) -> None:
    editor = world.member("editor", {None: [Permission.FLEET_VIEW, Permission.CONFIG_EDIT]})
    document = {
        "credentials": [{**_CREDENTIAL, "name": "Renamed"}],
        "routines": [_routine("sweep", project="winter")],
    }

    assert world.refused(editor, document) == [("routines", "sweep", "routine:edit", "winter")]

    both = world.member(
        "both", {None: [Permission.FLEET_VIEW, Permission.CONFIG_EDIT], "winter": [Permission.ROUTINE_EDIT]}
    )
    assert world.apply(both, document).status_code == 200


def test_every_missing_verb_is_listed_once_for_each_entry_and_area(world: _World) -> None:
    guest = seed_member_with(world.hub, "guest", {None: builtin_role(world.hub, Role.GUEST)})
    document = {
        "forges": [{**_FORGE, "name": "Forge"}],
        "work_sources": [{**_source("winter-issues"), "annotate": True}],
        "repositories": [{**_repo("winter-app"), "base_branch": "trunk"}],
        "projects": [
            {
                "slug": "winter",
                "name": "Renamed",
                "repositories": ["winter-app", "blizzard-app"],
                "landing_order": ["winter-app"],
            },
            {"slug": "new", "name": "New", "sources": ["winter-issues"]},
        ],
        "urgencies": [{"slug": "soon"}],
        "urgency_order": ["soon", *world.export()["urgency_order"]],
        "settings": {"default_urgency": "soon"},
        "scopes": [{"slug": "docs", "description": "Docs", "project": "new"}],
        "cadences": [_cadence(promote=True)],
    }

    assert sorted(world.refused(guest, document)) == sorted(
        [
            ("forges", "github", "config:edit", "tenant"),
            ("work_sources", "winter-issues", "config:edit", "tenant"),
            ("repositories", "winter-app", "config:edit", "tenant"),
            ("projects", "winter", "project:edit", "winter"),
            ("projects", "winter", "link:edit", "tenant"),  # blizzard-app joins
            ("projects", "winter", "link:edit", "winter"),  # winter-lib leaves, and the order changes
            ("projects", "new", "project:edit", "tenant"),
            ("projects", "new", "link:edit", "tenant"),
            ("urgencies", "soon", "config:edit", "tenant"),
            ("urgency_order", "urgency_order", "config:edit", "tenant"),
            ("settings", "settings", "config:edit", "tenant"),
            ("scopes", "docs", "routine:edit", "new"),
            ("cadences", "nightly", "cadence:edit", "winter"),
            ("cadences", "nightly", "chunk:control", "winter"),
        ]
    )


def test_a_landing_order_alone_needs_link_edit_in_its_project(world: _World, winter_only: dict[str, str]) -> None:
    document = {"projects": [{"slug": "winter", "landing_order": ["winter-lib", "winter-app"]}]}

    assert world.refused(winter_only, document) == [("projects", "winter", "link:edit", "winter")]

    linker = world.member("linker", {"winter": [Permission.FLEET_VIEW, Permission.LINK_EDIT]})
    assert world.apply(linker, document).status_code == 200


def test_a_link_editor_of_one_project_unlinks_by_file_and_may_not_link_again(world: _World) -> None:
    linker = world.member("linker", {"winter": [Permission.FLEET_VIEW, Permission.LINK_EDIT]})
    fewer = {"projects": [{"slug": "winter", "repositories": ["winter-app"]}]}
    assert world.apply(linker, fewer).status_code == 200
    # A repository no project of theirs links any more is hidden from them; the tenant's viewer still names it.
    viewer = world.member("viewer", {None: [Permission.FLEET_VIEW], "winter": [Permission.LINK_EDIT]})

    again = {"projects": [{"slug": "winter", "repositories": ["winter-app", "winter-lib"]}]}

    assert world.refused(viewer, again) == [("projects", "winter", "link:edit", "tenant")]


def test_a_cadence_made_to_promote_also_needs_chunk_control(world: _World) -> None:
    keeper = world.member("keeper", {"winter": [Permission.FLEET_VIEW, Permission.CADENCE_EDIT]})
    assert world.apply(keeper, {"cadences": [_cadence(promote=False)]}).status_code == 200

    promoting = {"cadences": [_cadence(promote=True)]}
    assert world.refused(keeper, promoting) == [("cadences", "nightly", "chunk:control", "winter")]

    controller = world.member(
        "controller", {"winter": [Permission.FLEET_VIEW, Permission.CADENCE_EDIT, Permission.CHUNK_CONTROL]}
    )
    assert world.apply(controller, promoting).status_code == 200
    # It promotes already, and the file leaves it so.
    viewer = world.member("viewer", {"winter": [Permission.FLEET_VIEW]})
    assert [o["op"] for o in world.apply(viewer, promoting).json()["outcomes"]] == ["unchanged"]


def test_a_retired_promoting_cadence_enabled_and_held_by_one_file_needs_no_chunk_control(world: _World) -> None:
    created = world.apply(world.admin, {"cadences": [_cadence(promote=True)]})
    assert created.status_code == 200, created.text
    (cadence,) = world.hub.client.get("/api/projects/winter/cadences", headers=world.admin).json()
    retired = world.hub.client.post(f"/api/cadences/{cadence['cadence_id']}/retire", json={}, headers=world.admin)
    assert retired.is_success, retired.text
    keeper = world.member("keeper", {"winter": [Permission.FLEET_VIEW, Permission.CADENCE_EDIT]})

    applied = world.apply(keeper, {"cadences": [_cadence(promote=False)]})

    assert [o["op"] for o in applied.json()["outcomes"]] == ["enable", "edit"]


def test_a_file_that_changes_nothing_needs_no_verb_but_the_view(world: _World) -> None:
    guest = seed_member_with(world.hub, "guest", {None: builtin_role(world.hub, Role.GUEST)})

    applied = world.apply(guest, world.export())

    assert applied.status_code == 200, applied.text
    assert {o["op"] for o in applied.json()["outcomes"]} == {"unchanged"}


def _winter_document(section: str, slug: str) -> dict[str, Any]:
    """A document whose ``section`` names ``slug`` as a member viewing only ``winter`` might."""
    return {
        "project declared": {"projects": [{"slug": slug, "name": "Taken"}]},
        "project declared nameless": {"projects": [{"slug": slug}]},
        "scope's project": {"scopes": [{"slug": "docs", "description": "Docs", "project": slug}]},
        "routine's project": {"routines": [_routine("sweep", project=slug)]},
        "cadence's project": {"cadences": [_cadence(promote=False, project=slug)]},
        "credential declared": {"credentials": [{**_CREDENTIAL, "slug": slug}]},
        "credential's secret": {"credentials": [{**_CREDENTIAL, "slug": "mine", "secret": slug}]},
        "credential's forge": {"credentials": [{**_CREDENTIAL, "slug": "mine", "forge": slug}]},
        "secret listed": {"secrets": [slug]},
        "forge declared": {"forges": [{**_FORGE, "slug": slug}]},
        "repository declared": {"repositories": [_repo("x") | {"slug": slug}]},
        "repository's credential": {"repositories": [{**_repo("winter-app"), "credential": slug}]},
        "repository's forge": {"repositories": [{**_repo("winter-app"), "forge": slug}]},
        "source declared": {"work_sources": [_source("x") | {"slug": slug}]},
        "source's credential": {"work_sources": [{**_source("winter-issues"), "credential": slug}]},
        "repository linked": {"projects": [{"slug": "winter", "repositories": ["winter-app", slug]}]},
        "repository ordered": {"projects": [{"slug": "winter", "landing_order": [slug]}]},
        "repository's branch": {"projects": [{"slug": "winter", "repository_branches": {slug: "main"}}]},
        "source linked": {"projects": [{"slug": "winter", "sources": ["winter-issues", slug]}]},
    }[section]


@pytest.mark.parametrize(
    ("section", "hidden"),
    [
        ("project declared", "blizzard"),
        ("project declared nameless", "blizzard"),
        ("project declared", "blizzard-before"),
        ("scope's project", "blizzard"),
        ("scope's project", "blizzard-before"),
        ("routine's project", "blizzard"),
        ("cadence's project", "blizzard"),
        ("credential declared", "acme-gh"),
        ("credential's secret", "acme-secret"),
        ("credential's forge", "github"),
        ("secret listed", "acme-secret"),
        ("forge declared", "github"),
        ("repository declared", "blizzard-app"),
        ("repository's credential", "acme-gh"),
        ("repository's forge", "github"),
        ("source declared", "blizzard-issues"),
        ("source's credential", "acme-gh"),
        ("repository linked", "blizzard-app"),
        ("repository ordered", "blizzard-app"),
        ("repository's branch", "blizzard-app"),
        ("source linked", "blizzard-issues"),
    ],
)
def test_a_hidden_name_answers_as_one_that_does_not_exist(
    world: _World, winter_only: dict[str, str], section: str, hidden: str
) -> None:
    if hidden == "blizzard-before":
        # ``blizzard`` leaves the slug the document names, so the slug names it still, for those who see it.
        for slug in ("blizzard-before", "blizzard"):
            path = f"/api/projects/{world.projects['blizzard']}"
            assert world.hub.client.patch(path, json={"slug": slug}, headers=world.admin).status_code == 200
    missing = "nobody-has-this"

    concealed = world.apply(winter_only, _winter_document(section, hidden))
    absent = world.apply(winter_only, _winter_document(section, missing))

    assert concealed.status_code == absent.status_code
    assert concealed.status_code in (403, 422)
    # The name as the applier wrote it, quoted, is the only difference; a problem's type spells ``blizzard`` too.
    echoed = concealed.text.replace(f"'{hidden}'", f"'{missing}'").replace(f'"{hidden}"', f'"{missing}"')
    assert echoed == absent.text


def test_sections_closed_to_the_applier_are_refused_beside_the_verbs_the_rest_lacks(
    world: _World, winter_only: dict[str, str]
) -> None:
    secret = ("secrets", "acme-secret", "config:edit", "tenant")
    scope = {"slug": "docs", "description": "Docs"}

    assert world.refused(winter_only, {"secrets": ["acme-secret"], "scopes": [scope]}) == [
        secret,
        ("scopes", "docs", "routine:edit", "winter"),
    ]
    # What refuses the rest goes unsaid while a section is closed.
    unplannable = {"secrets": ["acme-secret"], "scopes": [{**scope, "project": "nowhere"}]}
    assert world.refused(winter_only, unplannable) == [secret]


@pytest.mark.parametrize(
    "settings",
    [
        {"default_graph": "default"},
        {"default_graph": "another"},
        {"default_graph": None},
        {"default_urgency": "standard"},
        {"default_urgency": "standard", "default_graph": "default"},
    ],
    ids=["graph held", "graph other", "graph reset", "urgency held", "both held"],
)
def test_the_tenant_settings_are_refused_whatever_they_name_to_an_applier_who_may_not_read_them(
    world: _World, winter_only: dict[str, str], settings: dict[str, Any]
) -> None:
    held = world.export()["settings"]
    assert held == {"default_urgency": "standard", "default_graph": "default"}

    assert world.refused(winter_only, {"settings": settings}) == [("settings", "settings", "config:edit", "tenant")]


def test_a_changed_default_graph_needs_config_edit_from_the_tenants_viewer(world: _World) -> None:
    viewer = world.member("viewer", {None: [Permission.FLEET_VIEW]})

    assert world.refused(viewer, {"settings": {"default_graph": "another"}}) == [
        ("settings", "settings", "config:edit", "tenant")
    ]
    unchanged = world.apply(viewer, {"settings": {"default_graph": "default"}})
    assert [o["op"] for o in unchanged.json()["outcomes"]] == ["unchanged"]


def test_the_verb_that_changes_a_section_opens_it_to_an_applier_who_may_not_view_the_tenant(world: _World) -> None:
    editor = world.member("editor", {None: [Permission.CONFIG_EDIT], "winter": [Permission.FLEET_VIEW]})

    assert world.apply(editor, {k: _WORLD[k] for k in ("forges", "credentials", "repositories")}).status_code == 200


def test_an_entry_naming_no_project_acts_in_the_only_project_its_applier_sees(world: _World) -> None:
    scoper = world.member("scoper", {"winter": [Permission.FLEET_VIEW, Permission.ROUTINE_EDIT]})
    document = {"scopes": [{"slug": "docs", "description": "Docs"}]}

    assert world.apply(scoper, document).status_code == 200
    listed = world.hub.client.get("/api/projects/winter/scopes", headers=world.admin).json()
    assert "docs" in str(listed)

    ambiguous = world.apply(world.admin, document)
    assert ambiguous.status_code == 422, ambiguous.text
    (error,) = ambiguous.json()["errors"]
    assert [p["slug"] for p in error["projects"]] == ["blizzard", "default", "winter"]
