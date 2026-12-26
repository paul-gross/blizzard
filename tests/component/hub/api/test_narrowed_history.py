"""The exports and the record of what happened, over a store holding two projects: a member granted only ``winter`` reads
its rows alone, without a runner, forge or credential, from every route and both streams, and is given an export naming
what it leaves out, which no one can apply; a reader of the whole tenant gets every row in full."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.support.reach_seeds import seed_member_with, seed_role
from tests.support.scaffolding import runner_token
from tests.support.shell_fixture import failed_shell_event
from tests.support.two_projects_history import (
    HUBS_OWN,
    READS,
    RUNNERS_OWN,
    SINCE,
    TOLD,
    WITHHELD,
    History,
    seed_history,
)
from tests.support.two_projects_world import RUNNER_ID, RUNNER_NAME, TwoProjects, ok, two_projects
from winter_fleet.auth_core import Permission
from winter_fleet.hub.api import analytics

_EXPORTS = ("/api/config/export", "/api/config/export/full")
_OMITTED = ["forges", "credentials", "secrets", "settings"]


@pytest.fixture
def world(tmp_path: Path) -> TwoProjects:
    return two_projects(tmp_path)


@pytest.fixture
def history(world: TwoProjects) -> History:
    return seed_history(world)


@pytest.mark.parametrize("path", _EXPORTS)
def test_a_members_export_declares_its_project_and_names_what_it_omits(world: TwoProjects, path: str) -> None:
    answer = world.get(path, world.member)
    document = ok(answer)

    assert [each for each in world.blizzard.markers | world.tenant_markers if each in answer.text] == []
    assert document["omitted"] == _OMITTED
    assert [document[section] for section in _OMITTED] == [[], [], [], None]
    [project] = document["projects"]
    assert (project["slug"], project["sources"], project["repositories"]) == (
        "winter",
        ["winter-issues"],
        ["winter-winter-code"],
    )
    assert [(each["slug"], each["forge"]) for each in document["work_sources"]] == [("winter-issues", "")]
    assert [(each["slug"], each["forge"], each["credential"]) for each in document["repositories"]] == [
        ("winter-winter-code", "", "")
    ]
    assert document["urgencies"] == ok(world.get(path, world.guest))["urgencies"]


@pytest.mark.parametrize("path", _EXPORTS)
def test_a_tenant_wide_guests_export_is_whole_and_applies_back(world: TwoProjects, path: str) -> None:
    document = ok(world.get(path, world.guest))

    assert "omitted" not in document
    assert document["settings"] == {"default_urgency": "standard"}
    assert {each["slug"] for each in document["projects"]} == {"winter", "blizzard"}
    assert document["forges"] and document["credentials"] and document["secrets"]
    assert all(each["forge"] and each["credential"] for each in document["repositories"])
    applied = ok(world.hub.client.post("/api/config/apply", json=document, headers=world.admin))
    assert {outcome["op"] for outcome in applied["outcomes"]} == {"unchanged"}


@pytest.mark.parametrize("path", _EXPORTS)
def test_an_export_naming_what_it_omits_is_never_applied(world: TwoProjects, path: str) -> None:
    exported = ok(world.get(path, world.member))
    whole = ok(world.get(path, world.guest))

    documents: list[dict[str, Any]] = [exported, {**whole, "omitted": []}, {**whole, "omitted": None}]
    for document in documents:
        for headers in (world.member, world.admin):
            for query in ("", "?dry_run=true"):
                refused = world.hub.client.post(f"/api/config/apply{query}", json=document, headers=headers)
                [error] = ok(refused, 422)["errors"]
                assert (error["loc"], error["type"]) == (["body", "omitted"], "partial_export")


def test_a_member_reads_the_events_of_its_project_without_their_runner(world: TwoProjects, history: History) -> None:
    rows = ok(world.get("/api/events", world.member, since=SINCE))["events"]

    assert {row["chunk_id"] for row in rows} == {world.winter.chunk}
    assert {(row["runner_id"], row["runner_name"], row["detail"]) for row in rows} == {(None, None, None)}
    assert {row["kind"]: row["message"] for row in rows} == {TOLD: "the winter step overran", WITHHELD: ""}
    full = ok(world.get("/api/events", world.guest, since=SINCE))["events"]
    assert {row["kind"] for row in full} >= {TOLD, WITHHELD, RUNNERS_OWN, HUBS_OWN}
    assert {row["chunk_id"] for row in full} == {world.winter.chunk, world.blizzard.chunk, None}
    assert {row["runner_name"] for row in full if row["kind"] not in (HUBS_OWN, TOLD)} == {RUNNER_NAME}
    assert all(row["message"] and row["detail"] == {"host": RUNNER_NAME} for row in full)


@pytest.mark.parametrize(("retries", "kind"), [(0, "worker-lost"), (1, "attempt-failed")])
def test_a_member_reads_none_of_what_a_runner_wrote(world: TwoProjects, retries: int, kind: str) -> None:
    """The runner's own failure of a shell step names the environment it held; a hub-written kind's message is
    withheld too once a runner is the one reporting it."""
    environment = "borealis-env-7"
    failure = failed_shell_event(environment, retries=retries)
    assert failure["kind"] == kind and environment in failure["message"]
    forged = {"kind": "flow-landed", "severity": "info", "message": f"{environment} landed it"}
    payloads = [{**each, "chunk_id": world.winter.chunk} for each in (failure, forged)]
    facts = [{"seq": seq, "kind": "event.recorded", "payload": each} for seq, each in enumerate(payloads, start=1)]
    token = {"Authorization": f"Bearer {runner_token(RUNNER_ID)}"}
    ok(world.hub.client.post("/api/fleet/events", json={"runner_id": RUNNER_ID, "facts": facts}, headers=token))

    answer = world.get("/api/events", world.member)

    assert {row["kind"]: (row["message"], row["detail"]) for row in ok(answer)["events"]} == {
        kind: ("", None),
        "flow-landed": ("", None),
    }
    assert environment not in answer.text
    full = {row["kind"]: row["message"] for row in ok(world.get("/api/events", world.guest))["events"]}
    assert full == {kind: failure["message"], "flow-landed": forged["message"]}


def test_a_filter_by_runner_takes_the_tenant_wide_view(world: TwoProjects, history: History) -> None:
    for runner in (RUNNER_ID, "rn_unknown"):
        refused = world.get("/api/events", world.member, runner_id=runner)
        assert ok(refused, 403)["detail"] == "needs fleet:view in tenant"
    kept = ok(world.get("/api/events", world.guest, runner_id=RUNNER_ID, since=SINCE))["events"]
    assert {row["runner_id"] for row in kept} == {RUNNER_ID}


def test_a_member_reads_the_activity_of_its_project_alone(world: TwoProjects, history: History) -> None:
    rows = ok(world.get("/api/activity", world.member, since=SINCE, limit="200"))["activity"]
    full = ok(world.get("/api/activity", world.guest, since=SINCE, limit="200"))["activity"]

    theirs = {world.blizzard.chunk, world.blizzard.item_chunk, f"ch_{world.blizzard.fleet_item}"}
    assert world.winter.chunk in {row["chunk_id"] for row in rows}
    assert {row["chunk_id"] for row in rows} & (theirs | {None}) == set()
    assert {(row["runner_id"], row["runner_name"]) for row in rows} == {(None, None)}
    assert {row["chunk_id"] for row in full} >= {world.winter.chunk, world.blizzard.chunk, None}
    assert [row["runner_name"] for row in full if row["type"] == "runner-changed"] == [RUNNER_NAME]


def test_a_member_reads_the_changes_concerning_its_project_alone(world: TwoProjects) -> None:
    page = ok(world.get("/api/config/changes", world.member, limit="200"))
    full = ok(world.get("/api/config/changes", world.guest, limit="200"))

    assert page["total"] == len(page["changes"]) > 0
    assert {change["project_id"] for change in page["changes"]} == {world.winter.project}
    assert {change["project_id"] for change in full["changes"]} == {
        world.winter.project,
        world.blizzard.project,
        None,
    }
    # A hidden record's key reads as an unknown one's.
    for kind, hidden in (("project", "blizzard"), ("repository", "blizzard-blizzard-code"), ("forge", "github")):
        asked = {"record_kind": kind}
        found = ok(world.get("/api/config/changes", world.member, **asked, record_key=hidden))
        assert found == ok(world.get("/api/config/changes", world.member, **asked, record_key="nowhere"))
        assert found["changes"] == []


def test_spend_totals_the_chunks_a_caller_may_see(world: TwoProjects, history: History) -> None:
    def tokens(headers: dict[str, str], **params: str) -> int:
        return ok(world.get("/api/spend", headers, since=SINCE, **params))["input_tokens"]

    assert tokens(world.member) == 2 * history.winter.tokens
    assert tokens(world.guest) == 2 * (history.winter.tokens + history.blizzard.tokens)
    assert tokens(world.guest, project="blizzard") == 2 * history.blizzard.tokens
    assert world.get("/api/spend", world.member, since=SINCE, project="blizzard").status_code == 422


def _lines(world: TwoProjects, path: str, headers: dict[str, str]) -> list[dict[str, Any]]:
    answer = world.hub.client.get(path, headers=headers)
    assert answer.status_code == 200, answer.text
    return [json.loads(line) for line in answer.text.splitlines()]


def test_a_stream_keeps_to_the_callers_projects_until_its_last_row(
    world: TwoProjects, history: History, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each stream reads one row a page, so every row after the first comes from a read made once the answer began."""
    for lines in (analytics.ndjson_lines, analytics.chunk_spend_ndjson_lines):
        assert lines.__kwdefaults__ is not None
        monkeypatch.setitem(lines.__kwdefaults__, "batch_size", 1)
    winter, blizzard = world.winter, world.blizzard

    events = _lines(world, "/api/analytics/events/ndjson", history.reader)
    spend = _lines(world, "/api/analytics/spend/chunks/ndjson", history.reader)

    assert [event["chunk_id"] for event in events] == [winter.chunk] * READS
    assert sorted(row["chunk_id"] for row in spend) == sorted([winter.chunk, winter.item_chunk])
    every = _lines(world, "/api/analytics/events/ndjson", history.everywhere)
    assert sorted(event["chunk_id"] for event in every) == sorted([winter.chunk, blizzard.chunk] * READS)
    assert len(_lines(world, "/api/analytics/spend/chunks/ndjson", history.everywhere)) == 4


def test_analytics_count_the_transcripts_a_caller_may_read(world: TwoProjects, history: History) -> None:
    def files(headers: dict[str, str]) -> set[str]:
        return {row["key"] for row in ok(world.get("/api/analytics/counts/files", headers))["counts"]}

    winter = {f"src/winter_{at}.py" for at in range(READS)}
    assert files(history.reader) == winter
    assert files(history.everywhere) == winter | {f"src/blizzard_{at}.py" for at in range(READS)}
    # Viewing the other project shows none of what its workers did.
    viewer = seed_role(world.hub, [Permission.FLEET_VIEW])
    reader = seed_role(world.hub, [Permission.TRANSCRIPT_READ])
    both = seed_member_with(world.hub, "both", {None: viewer, world.winter.project: reader})
    assert files(both) == winter


@pytest.mark.parametrize("asked", ["project", "source"])
def test_a_hidden_analytics_filter_answers_as_an_unknown_one(world: TwoProjects, history: History, asked: str) -> None:
    value = {"project": world.blizzard.project, "source": world.blizzard.source}[asked]

    hidden = world.get("/api/analytics/events", history.reader, **{asked: value})
    unknown = world.get("/api/analytics/events", history.reader, **{asked: "777"})

    assert hidden.status_code == unknown.status_code == 422, hidden.text
    assert hidden.text.replace(value, "777") == unknown.text


def test_a_hidden_chunks_transcripts_answer_as_an_unknown_chunks(world: TwoProjects, history: History) -> None:
    def index(chunk: str, headers: dict[str, str]) -> Any:
        return world.get(f"/api/chunks/{chunk}/transcripts", headers)

    [segment] = ok(index(world.winter.chunk, history.reader))["segments"]
    assert segment["segment_id"] == history.winter.segment
    for suffix in ("", f"/{history.blizzard.segment}"):
        hidden = world.get(f"/api/chunks/{world.blizzard.chunk}/transcripts{suffix}", history.reader)
        unknown = world.get(f"/api/chunks/777/transcripts{suffix}", history.reader)
        assert hidden.status_code == unknown.status_code == 404, hidden.text
        assert hidden.text.replace(world.blizzard.chunk, "777") == unknown.text
        assert ok(world.get(f"/api/chunks/{world.blizzard.chunk}/transcripts{suffix}", history.everywhere))
