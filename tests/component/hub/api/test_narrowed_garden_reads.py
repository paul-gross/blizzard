"""The garden, routine, scope, cadence and run views over two projects' gardens: what a member granted only ``winter``
is shown in place of what it may not see, and that a guest of the whole tenant is shown all of it."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest

from tests.support.reach_seeds import builtin_role, seed_member_with, seed_role
from tests.support.scaffolding import seed_project
from tests.support.two_projects_garden import SHARED_REPO, SPAN, TAKEOVER, Garden, seed_garden
from tests.support.two_projects_world import TwoProjects, ok, two_projects
from winter_fleet.auth_core import Permission, Role


@pytest.fixture
def world(tmp_path: Path) -> TwoProjects:
    return two_projects(tmp_path)


@pytest.fixture
def garden(world: TwoProjects) -> Garden:
    return seed_garden(world)


def test_a_member_lists_its_projects_garden_and_a_guest_every_projects(world: TwoProjects, garden: Garden) -> None:
    mine, theirs = garden.winter, garden.blizzard

    def ids(path: str, key: str, headers: dict[str, str], params: dict[str, str]) -> set[str]:
        answer = ok(world.get(path, headers, **params))
        if isinstance(answer, dict):
            answer = cast("dict[str, Any]", answer)[path.removeprefix("/api/").removeprefix("garden-")]
        return {row[key] for row in cast("list[dict[str, str]]", answer)}

    for path, key, params, shown, hidden in (
        ("/api/findings", "finding_id", {"include_gone": "true"}, {mine.finding, mine.superseded}, theirs.finding),
        ("/api/garden-proposals", "proposal_id", {}, {mine.proposal, mine.passed}, theirs.proposal),
        ("/api/routines", "routine_id", {}, {mine.routine}, theirs.routine),
        ("/api/scopes", "slug", {}, {mine.scope}, theirs.scope),
        ("/api/cadences", "cadence_id", {}, {mine.cadence}, theirs.cadence),
        ("/api/runs", "chunk_id", SPAN, {mine.run}, theirs.run),
    ):
        assert ids(path, key, world.member, params) == shown, path
        assert ids(path, key, world.guest, params) >= shown | {hidden}, path


def test_counts_cover_the_members_project_alone(world: TwoProjects, garden: Garden) -> None:
    def classes(headers: dict[str, str]) -> list[str]:
        return ok(world.get("/api/findings/classes", headers))

    def created(headers: dict[str, str]) -> dict[str, int]:
        rows = ok(world.get("/api/routines/proposal-counts", headers, **SPAN))["rows"]
        return {row["project_slug"]: row["created"] for row in rows}

    def landed(headers: dict[str, str]) -> int:
        [baseline] = ok(world.get(f"/api/routines/{garden.winter.routine}/baselines", headers))
        [repo] = baseline["repos"]
        assert repo["repo"] == SHARED_REPO
        return repo["landed_since"]

    assert (classes(world.member), classes(world.guest)) == (["winter-class"], ["blizzard-class", "winter-class"])
    assert (created(world.member), created(world.guest)) == ({"winter": 2}, {"winter": 2, "blizzard": 2})
    # Both projects land in one repository name; only the landings of visible chunks count.
    assert (landed(world.member), landed(world.guest)) == (1, 2)


def test_a_superseded_finding_names_its_absorber_only_to_a_reader_who_may_see_it(
    world: TwoProjects, garden: Garden
) -> None:
    def absorber(headers: dict[str, str]) -> tuple[str, str | None]:
        fact = ok(world.get(f"/api/findings/{garden.winter.superseded}", headers))["facts"][-1]
        return fact["kind"], fact["superseded_by"]

    assert absorber(world.member) == ("superseded", None)
    assert absorber(world.guest) == ("superseded", garden.blizzard.finding)


def test_an_escalated_run_gives_its_takeover_commands_only_to_a_tenant_wide_reader(
    world: TwoProjects, garden: Garden
) -> None:
    def commands(headers: dict[str, str]) -> list[tuple[str, str]]:
        [row] = [r for r in ok(world.get("/api/runs", headers, **SPAN)) if r["chunk_id"] == garden.winter.run]
        detail = ok(world.get(f"/api/runs/{garden.winter.run}", headers))
        nested = ok(world.get(f"/api/projects/winter/runs/{garden.winter.run}", headers))
        return [
            (each["escalation"]["takeover_command"], each["escalation"]["wrapped_takeover_command"])
            for each in (row, detail, nested)
        ]

    assert commands(world.member) == [("", "")] * 3
    assert commands(world.guest) == [(TAKEOVER, f"{TAKEOVER} --wrapped")] * 3


def test_a_run_and_its_errand_read_in_full_to_a_member_of_its_project(world: TwoProjects, garden: Garden) -> None:
    detail = ok(world.get(f"/api/runs/{garden.winter.run}", world.member))
    [delivered] = detail["sets"]
    [errand] = ok(world.get(f"/api/cadences/{garden.winter.cadence}/errands", world.member))

    assert detail["cadence"]["cadence_id"] == garden.winter.cadence
    assert [added["finding_id"] for added in delivered["added"]] == [garden.winter.finding, garden.winter.superseded]
    assert [observed["summary"] for observed in delivered["observed"]] == ["winter"]
    assert errand["last_run"]["chunk_id"] == garden.winter.run


@pytest.mark.parametrize("record", ["routine", "cadence", "finding", "proposal", "run"])
def test_a_hidden_garden_record_answers_as_an_unknown_one(world: TwoProjects, garden: Garden, record: str) -> None:
    path = {
        "routine": "/api/routines/{}",
        "cadence": "/api/cadences/{}/errands",
        "finding": "/api/findings/{}",
        "proposal": "/api/garden-proposals/{}",
        "run": "/api/projects/winter/runs/{}",
    }[record]
    value = getattr(garden.blizzard, record)

    hidden = world.get(path.format(value), world.member)
    unknown = world.get(path.format("777"), world.member)

    assert hidden.status_code == unknown.status_code == 404, hidden.text
    assert hidden.text.replace(value, "777") == unknown.text


def test_a_view_naming_no_project_reads_the_only_one_its_caller_views(world: TwoProjects, garden: Garden) -> None:
    scope, routine = garden.winter.scope, garden.winter.routine_slug

    assert ok(world.get(f"/api/scopes/{scope}", world.member))["project_slug"] == "winter"
    assert ok(world.get(f"/api/scopes/{scope}/routines", world.member)) == [garden.winter.routine]
    assert len(ok(world.get("/api/findings", world.member, routine=routine))["findings"]) == 1
    refused = world.get(f"/api/scopes/{scope}", world.guest)
    assert (refused.status_code, len(refused.json()["projects"])) == (422, 2)


def test_a_project_filter_names_the_verb_to_a_caller_who_reaches_the_project_without_viewing_it(
    world: TwoProjects,
) -> None:
    editor = seed_role(world.hub, [Permission.ROUTINE_EDIT])
    guest = builtin_role(world.hub, Role.GUEST)
    headers = seed_member_with(world.hub, "editor", {world.winter.project: guest, world.blizzard.project: editor})

    refused = world.get("/api/routines", headers, project="blizzard")

    assert refused.status_code == 403, refused.text
    assert (refused.json()["verb"], refused.json()["area"]) == (str(Permission.FLEET_VIEW), "blizzard")


def test_a_page_of_several_projects_is_not_cut_short_by_hidden_rows(world: TwoProjects, garden: Garden) -> None:
    hail = seed_project(world.hub.engine, "hail")
    filed: dict[str, object] = {"class": "c", "title": "hail", "body": "b", "findings": []}
    path = f"/api/projects/{hail}/garden-proposals"
    ok(world.hub.client.post(path, json=filed, headers=world.admin), 201)
    guest = builtin_role(world.hub, Role.GUEST)
    headers = seed_member_with(world.hub, "both", {world.winter.project: guest, world.blizzard.project: guest})

    [shown] = ok(world.get("/api/garden-proposals", headers, limit="1"))["proposals"]

    assert shown["project_slug"] in ("winter", "blizzard")
