"""What a refusal tells a member granted only ``winter`` about ``blizzard``: nothing that names it. A chunk they cannot
see reads as one in another project, a list holds the sources they see, and naming a hidden record is refused as naming
a missing one — while a member who sees the whole tenant is told every id, in the released words and fields."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

import httpx2
import pytest

from tests.support.reach_seeds import builtin_role, seed_member_with
from tests.support.scaffolding import link_project
from tests.support.two_projects_garden import seed_garden
from tests.support.two_projects_world import ProjectRows, TwoProjects, ok, two_projects
from winter_fleet.auth_core import Role
from winter_fleet.wire.chunk import CHUNK_IN_ANOTHER_PROJECT, INGEST_TOKEN_UNCLAIMED, POINTER_ALREADY_HELD

#: A project's administrator there alone, and one across the tenant: each may make every act these refusals answer.
Callers = Mapping[str, dict[str, str]]


@pytest.fixture
def world(tmp_path: Path) -> TwoProjects:
    return two_projects(tmp_path)


@pytest.fixture
def callers(world: TwoProjects) -> Callers:
    admin = builtin_role(world.hub, Role.ADMIN)
    return {
        "winter": seed_member_with(world.hub, "winterer", {world.winter.project: admin}),
        "tenant": seed_member_with(world.hub, "tenanter", {None: admin}),
    }


def _refused(response: httpx2.Response, status: int, world: TwoProjects) -> dict[str, Any]:
    """The body of a refusal that names nothing of ``blizzard``'s; every problem's type and code aside, which carry
    the word."""
    body = ok(response, status)
    told = response.text.replace("urn:blizzard:", "")
    assert [marker for marker in world.blizzard.markers if marker in told] == []
    return body


def _ingest(world: TwoProjects, headers: dict[str, str], *tokens: str, project: str | None = None) -> httpx2.Response:
    body: dict[str, Any] = {"tokens": list(tokens)} | ({} if project is None else {"project": project})
    return world.hub.client.post("/api/chunks", json=body, headers=headers)


def _depend(world: TwoProjects, dependent: str, prerequisite: str, headers: dict[str, str]) -> httpx2.Response:
    body = {"prerequisite_chunk_id": prerequisite}
    return world.hub.client.post(f"/api/chunks/{dependent}/dependencies", json=body, headers=headers)


def _hold_the_next_item(world: TwoProjects) -> tuple[str, str]:
    """A ``blizzard`` chunk holding the ref the hub's own source allocates next: that ref, and the chunk."""
    filed = {"title": "last", "body": "b"}
    params = {"project": world.winter.project}
    last = ok(world.hub.client.post("/api/work-sources/hub/items", params=params, json=filed, headers=world.admin), 201)
    ref = str(int(last["ref"]) + 1)
    held = ok(_ingest(world, world.admin, f"hub:{ref}", project=world.blizzard.project), 201)
    return ref, held["chunk_id"]


def test_an_ingest_of_an_item_a_hidden_chunk_holds_names_no_chunk(world: TwoProjects, callers: Callers) -> None:
    source = world.winter.source
    link_project(world.hub.engine, project=world.blizzard.project, source=source)
    held = ok(_ingest(world, world.admin, f"{source}:7", project=world.blizzard.project), 201)["chunk_id"]

    hidden = _ingest(world, callers["winter"], f"{source}:7")
    seen = _ingest(world, callers["tenant"], f"{source}:7", project=world.winter.project)

    refusal = _refused(hidden, 409, world)
    assert held not in hidden.text
    assert (refusal["type"], refusal["existing_chunk_id"]) == (POINTER_ALREADY_HELD, CHUNK_IN_ANOTHER_PROJECT)
    assert ok(seen, 409) == {**refusal, "existing_chunk_id": held}


@pytest.mark.parametrize("act", ["run", "accept", "file"])
def test_a_mint_whose_ref_a_hidden_chunk_holds_names_no_chunk(world: TwoProjects, callers: Callers, act: str) -> None:
    garden = seed_garden(world)
    path, body = {
        "run": (f"/api/routines/{garden.winter.routine}/run", {}),
        "accept": (f"/api/garden-proposals/{garden.winter.proposal}/accept", {"mint_work_item": True}),
        "file": ("/api/work-sources/hub/items", {"title": "t", "body": "b"}),
    }[act]
    params = {"project": world.winter.project} if act == "file" else {}
    for caller in ("winter", "tenant"):
        ref, held = _hold_the_next_item(world)

        response = world.hub.client.post(path, params=params, json=body, headers=callers[caller])

        refusal = ok(response, 409)
        told = CHUNK_IN_ANOTHER_PROJECT if caller == "winter" else held
        assert (refusal["type"], refusal["ref"], refusal["existing_chunk_id"]) == (POINTER_ALREADY_HELD, ref, told)
        if caller == "winter":
            _refused(response, 409, world)
            assert held not in response.text


def test_a_token_of_a_hidden_source_is_refused_as_unclaimed_beside_the_sources_the_caller_sees(
    world: TwoProjects, callers: Callers
) -> None:
    member, theirs = callers["winter"], f"{world.blizzard.source}:1"

    hidden = ok(_ingest(world, member, theirs), 422)
    unknown = ok(_ingest(world, member, "nobody:1"), 422)

    assert hidden["type"] == INGEST_TOKEN_UNCLAIMED
    assert hidden["detail"].replace(theirs, "nobody:1") == unknown["detail"]
    assert unknown["detail"].endswith("(configured: hub, winter-issues)")
    assert ok(_ingest(world, member, f"{world.winter.source}:9", theirs), 422) == hidden
    everything = ok(_ingest(world, callers["tenant"], "nobody:1"), 422)
    assert everything["detail"].endswith("(configured: blizzard-issues, hub, winter-issues)")


def test_a_released_client_ingests_without_naming_a_project(world: TwoProjects, callers: Callers) -> None:
    """Beside a source both projects link, which leaves a tenant-wide caller to choose."""
    source = world.winter.source
    link_project(world.hub.engine, project=world.blizzard.project, source=source)

    for token in (f"{source}:21", "hub:9001"):
        ingested = ok(_ingest(world, callers["winter"], token), 201)
        assert ingested["project_id"] == world.winter.project

    choice = ok(_ingest(world, callers["tenant"], f"{source}:22"), 422)
    assert sorted(project["slug"] for project in choice["projects"]) == ["blizzard", "winter"]


def test_a_proposal_citing_a_hidden_finding_is_refused_as_citing_an_unknown_one(
    world: TwoProjects, callers: Callers
) -> None:
    garden = seed_garden(world)

    def cite(finding: str, headers: dict[str, str]) -> httpx2.Response:
        body = {"class": "c", "title": "t", "body": "b", "findings": [finding]}
        return world.hub.client.post("/api/garden-proposals", json=body, headers=headers)

    hidden = ok(cite(garden.blizzard.finding, callers["winter"]), 422)
    unknown = _refused(cite("fin_nowhere", callers["winter"]), 422, world)

    assert hidden["detail"].replace(garden.blizzard.finding, "fin_nowhere") == unknown["detail"]


def test_a_cycle_through_a_hidden_chunk_names_only_the_two_the_caller_did(world: TwoProjects, callers: Callers) -> None:
    first, last = world.winter.chunk, world.winter.item_chunk
    ok(_depend(world, first, world.blizzard.chunk, world.admin), 202)
    ok(_depend(world, world.blizzard.chunk, last, world.admin), 202)

    refusal = _refused(_depend(world, last, first, callers["winter"]), 409, world)

    assert (refusal["dependent_chunk_id"], refusal["prerequisite_chunk_id"]) == (last, first)
    assert ok(_depend(world, last, first, callers["tenant"]), 409) == refusal


def _held_by_dependents(world: TwoProjects, subject: ProjectRows) -> list[str]:
    """``subject``'s filed item's chunk, a prerequisite of one ``winter`` chunk and two ``blizzard`` ones; the three,
    sorted."""
    dependents = [world.winter.chunk, world.blizzard.chunk, world.blizzard.item_chunk]
    for dependent in dependents:
        ok(_depend(world, dependent, subject.item_chunk, world.admin), 202)
    return sorted(dependents)


def test_a_deletion_hidden_chunks_block_tells_neither_which_nor_how_many(world: TwoProjects, callers: Callers) -> None:
    subject = world.winter.item_chunk
    dependents = _held_by_dependents(world, world.winter)

    def delete(headers: dict[str, str]) -> httpx2.Response:
        return world.hub.client.request("DELETE", f"/api/chunks/{subject}", json={}, headers=headers)

    def said(names: list[str]) -> str:
        return (
            f"chunk {subject} is a standing prerequisite for {', '.join(names)} and cannot be deleted while depended on"
        )

    assert _refused(delete(callers["winter"]), 409, world)["detail"] == said(
        [world.winter.chunk, CHUNK_IN_ANOTHER_PROJECT]
    )
    assert ok(delete(callers["tenant"]), 409)["detail"] == said(dependents)


def test_a_withdrawal_hidden_chunks_block_tells_neither_which_nor_how_many(
    world: TwoProjects, callers: Callers
) -> None:
    item, holder = world.winter.item, world.winter.item_chunk
    dependents = _held_by_dependents(world, world.winter)

    def withdraw(headers: dict[str, str]) -> httpx2.Response:
        return world.hub.client.delete(f"/api/work-sources/hub/items/{item}", headers=headers)

    def said(names: list[str]) -> str:
        return f"hub:{item}'s holder {holder} is a standing prerequisite for {', '.join(names)}"

    assert _refused(withdraw(callers["winter"]), 409, world)["detail"] == said(
        [world.winter.chunk, CHUNK_IN_ANOTHER_PROJECT]
    )
    assert ok(withdraw(callers["tenant"]), 409)["detail"] == said(dependents)


def test_a_withdrawal_a_live_chunk_blocks_names_the_holder_its_caller_sees(
    world: TwoProjects, callers: Callers
) -> None:
    item, holder = world.winter.item, world.winter.item_chunk
    ok(world.hub.client.post(f"/api/chunks/{holder}/pause", json={}, headers=world.admin), 202)

    for headers in callers.values():
        refused = world.hub.client.delete(f"/api/work-sources/hub/items/{item}", headers=headers)
        assert ok(refused, 409)["detail"] == f"hub:{item} is held by live chunk {holder}"


_WINTER = "/api/projects/winter"


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", _WINTER + "/repository-links/{repository}/retire", None),
        ("PATCH", _WINTER + "/repository-links/{repository}", {"base_branch": "next"}),
        ("POST", _WINTER + "/repository-links/{repository}/checks", {"slug": "s", "command": "make"}),
        ("PUT", _WINTER + "/landing-order", {"repositories": ["{repository}"]}),
        ("POST", _WINTER + "/landing-order/position", {"repository": "{repository}", "after_repository": None}),
        ("POST", _WINTER + "/source-links/{source}/retire", None),
        ("POST", "/api/work-sources/{source}/items", {"title": "t", "body": "b"}),
        ("PATCH", "/api/work-sources/{source}/items/1", {"title": "t"}),
        ("DELETE", "/api/work-sources/{source}/items/1", None),
    ],
)
def test_a_write_naming_a_hidden_repository_or_source_is_refused_as_naming_a_missing_one(
    world: TwoProjects, callers: Callers, method: str, path: str, body: dict[str, Any] | None
) -> None:
    def named(value: str) -> httpx2.Response:
        def fill(text: Any) -> Any:
            if isinstance(text, list):
                return [fill(each) for each in cast("list[object]", text)]
            return text.format(repository=value, source=value) if isinstance(text, str) else text

        filled = None if body is None else {key: fill(each) for key, each in body.items()}
        headers = {**callers["winter"], "If-Match": "0"}
        return world.hub.client.request(method, fill(path), json=filled, headers=headers)

    slug = "blizzard-blizzard-code" if "{repository}" in f"{path}{body}" else world.blizzard.source
    hidden, missing = named(slug), named("nowhere")

    assert hidden.status_code == missing.status_code in (404, 422), (hidden.text, missing.text)
    assert hidden.text.replace(slug, "nowhere") == missing.text
    assert world.blizzard.repository not in hidden.text


def test_an_unlink_repeated_by_a_caller_the_link_was_all_that_showed_it_to_finds_nothing(
    world: TwoProjects, callers: Callers
) -> None:
    path = f"{_WINTER}/source-links/{world.winter.source}/retire"

    assert ok(world.hub.client.post(path, headers=callers["winter"]))["linked"] is False
    assert world.hub.client.post(path, headers=callers["winter"]).status_code == 404
    assert ok(world.hub.client.post(path, headers=callers["tenant"]))["linked"] is False
