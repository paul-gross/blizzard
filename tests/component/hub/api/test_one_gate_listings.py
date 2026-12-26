"""The one gate over the tenant-wide listings: a member granted ``fleet:view`` in one project reads events, activity,
scopes, routines, and cadences narrowed to that project while a tenant-wide viewer reads every project's; the event
stream answers a hidden ``?project=`` as an unknown one; and a built-in role linking or retiring a work source on a
missing project is refused for the verb while an admin finds it missing."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest

from tests.support.gate_decisions import GATE_YAML
from tests.support.reach_seeds import builtin_role, seed_member_with
from tests.support.scaffolding import (
    FakeWorkSource,
    HubHarness,
    build_hub,
    default_project,
    link_project,
    seed_fake_work_sources,
    seed_project,
    seed_session,
    seed_user,
)
from winter_fleet.auth_core import Permission, Role
from winter_fleet.foundation.event_log import EventLogSeverity
from winter_fleet.hub.config import AUTH_MODE_OAUTH
from winter_fleet.hub.domain.chunk.ports.events import IReadChunkEventsRepository
from winter_fleet.hub.store.internal.chunk_events_store import ChunkEventsStore
from winter_fleet.wire.auth import PERMISSION_REQUIRED


@dataclass(frozen=True)
class World:
    hub: HubHarness
    admin: dict[str, str]
    member: dict[str, str]
    alpha: str
    beta: str


@pytest.fixture
def world(tmp_path: Path) -> World:
    """Two projects — ``alpha`` drawing from source ``a``, ``beta`` from ``b`` — a superuser to seed through, and a
    member holding built-in ``guest`` in ``alpha`` only."""
    hub = build_hub(
        tmp_path, auth_mode=AUTH_MODE_OAUTH, work_sources={n: FakeWorkSource(name=n) for n in ("a", "b")}, link=False
    )
    seed_fake_work_sources(hub.engine, ("a", "b"), tmp_path=tmp_path, link=False)
    alpha = default_project(hub.engine)
    beta = seed_project(hub.engine, "beta")
    link_project(hub.engine, project=alpha, source="a")
    link_project(hub.engine, project=beta, source="b")
    admin = _signed_in(hub, "root", Role.SUPERUSER)
    member = seed_member_with(hub, "viewer", {alpha: builtin_role(hub, Role.GUEST)})
    return World(hub, admin, member, alpha, beta)


def _signed_in(hub: HubHarness, username: str, role: Role) -> dict[str, str]:
    return {"Cookie": f"bz_session={seed_session(hub, seed_user(hub, username=username, role=role))}"}


def _ok(response: httpx2.Response, status: int = 200) -> Any:
    assert response.status_code == status, response.text
    return response.json()


def _ingest(world: World, token: str, project: str) -> str:
    body = {"tokens": [token], "project": project}
    return _ok(world.hub.client.post("/api/chunks", json=body, headers=world.admin), 201)["chunk_id"]


def _log(world: World, kind: str, chunk_id: str) -> None:
    events = world.hub.default_adapter(IReadChunkEventsRepository)
    assert isinstance(events, ChunkEventsStore), "the feed rows are written through the hub's own events store"
    events.record_event(
        severity=EventLogSeverity.WARNING,
        kind=kind,
        runner_id=None,
        chunk_id=chunk_id,
        lease_id=None,
        node_name=None,
        message=kind,
        detail=None,
        at=world.hub.clock.now(),
    )
    world.hub.clock.advance(timedelta(seconds=1))


def test_events_and_activity_narrow_to_the_members_project(world: World) -> None:
    mine = _ingest(world, "a:1", world.alpha)
    theirs = _ingest(world, "b:1", world.beta)
    _log(world, "alpha-chunk", mine)
    _log(world, "beta-chunk", theirs)
    client = world.hub.client

    def event_chunks(headers: dict[str, str]) -> set[str]:
        return {e["chunk_id"] for e in _ok(client.get("/api/events", headers=headers))["events"] if e["chunk_id"]}

    def activity_chunks(headers: dict[str, str]) -> set[str]:
        rows = _ok(client.get("/api/activity", headers=headers))["activity"]
        return {r["chunk_id"] for r in rows if r["chunk_id"]}

    assert event_chunks(world.member) == {mine}
    assert event_chunks(world.admin) == {mine, theirs}
    assert activity_chunks(world.member) == {mine}
    assert activity_chunks(world.admin) == {mine, theirs}


def test_the_event_stream_answers_a_hidden_project_as_an_unknown_one(world: World) -> None:
    client = world.hub.client

    hidden = client.get("/api/events/stream", params={"project": world.beta}, headers=world.member)
    by_slug = client.get("/api/events/stream", params={"project": "beta"}, headers=world.member)
    unknown = client.get("/api/events/stream", params={"project": "nope"}, headers=world.member)

    assert (hidden.status_code, by_slug.status_code, unknown.status_code) == (422, 422, 422), unknown.text
    assert hidden.text.replace(world.beta, "nope") == unknown.text
    assert by_slug.text.replace("beta", "nope") == unknown.text


def test_garden_listings_narrow_to_the_members_project(world: World) -> None:
    client = world.hub.client
    _ok(client.post("/api/graphs", json={"definition_yaml": GATE_YAML}, headers=world.admin), 201)
    for project, slug in ((world.alpha, "alpha-scope"), (world.beta, "beta-scope")):
        scope = {"slug": slug, "description": ""}
        _ok(client.post(f"/api/projects/{project}/scopes", json=scope, headers=world.admin), 201)
        routine = {"slug": f"{slug}-r", "name": slug, "graph_name": "default-delivery", "default_scope_slug": slug}
        _ok(client.post(f"/api/projects/{project}/routines", json=routine, headers=world.admin), 201)
        cadence = {"slug": f"{slug}-c", "spacing": "1h"}
        _ok(client.post(f"/api/projects/{project}/cadences", json=cadence, headers=world.admin), 201)

    def slugs(path: str, headers: dict[str, str]) -> set[str]:
        return {row["slug"] for row in _ok(client.get(path, headers=headers))}

    assert slugs("/api/scopes", world.member) == {"alpha-scope"}
    assert slugs("/api/scopes", world.admin) == {"alpha-scope", "beta-scope"}
    assert slugs(f"/api/projects/{world.alpha}/scopes", world.member) == {"alpha-scope"}
    assert client.get(f"/api/projects/{world.beta}/scopes", headers=world.member).status_code == 404
    assert slugs(f"/api/projects/{world.beta}/scopes", world.admin) == {"beta-scope"}
    assert slugs("/api/routines", world.member) == {"alpha-scope-r"}
    assert slugs("/api/routines", world.admin) == {"alpha-scope-r", "beta-scope-r"}
    assert slugs("/api/cadences", world.member) == {"alpha-scope-c"}
    assert slugs("/api/cadences", world.admin) == {"alpha-scope-c", "beta-scope-c"}
    assert slugs(f"/api/projects/{world.alpha}/cadences", world.member) == {"alpha-scope-c"}
    assert client.get(f"/api/projects/{world.beta}/cadences", headers=world.member).status_code == 404
    assert slugs(f"/api/projects/{world.beta}/cadences", world.admin) == {"beta-scope-c"}


@pytest.mark.parametrize("role", [Role.GUEST, Role.CONTRIBUTOR])
def test_a_built_in_role_linking_a_source_on_a_missing_project_is_refused_the_verb(world: World, role: Role) -> None:
    caller = _signed_in(world.hub, str(role), role)
    client = world.hub.client

    for response in (
        client.put("/api/projects/nope/source-links/a", headers=caller),
        client.post("/api/projects/nope/source-links/a/retire", headers=caller),
    ):
        body = _ok(response, 403)
        assert (body["type"], body["verb"]) == (PERMISSION_REQUIRED, str(Permission.LINK_EDIT))


def test_an_admin_linking_a_source_on_a_missing_project_finds_it_missing(world: World) -> None:
    client = world.hub.client

    assert client.put("/api/projects/nope/source-links/a", headers=world.admin).status_code == 404
    assert client.post("/api/projects/nope/source-links/a/retire", headers=world.admin).status_code == 404


def test_a_partial_viewers_hub_items_are_not_crowded_out_by_newer_hidden_ones(world: World) -> None:
    client = world.hub.client

    def create(project: str, title: str) -> str:
        created = client.post(
            "/api/work-sources/hub/items",
            params={"project": project},
            json={"title": title, "body": "b"},
            headers=world.admin,
        )
        assert created.status_code == 201, created.text
        return created.json()["ref"]

    mine = create(world.alpha, "mine")
    for index in range(3):
        create(world.beta, f"theirs {index}")
    member = seed_member_with(world.hub, "dev", {world.alpha: builtin_role(world.hub, Role.CONTRIBUTOR)})

    listed = client.get("/api/work-sources/hub/items", params={"limit": 1}, headers=member)

    assert listed.status_code == 200, listed.text
    assert [item["ref"] for item in listed.json()["items"]] == [mine]
