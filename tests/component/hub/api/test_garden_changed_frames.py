"""The frames that keep an open Gardening page current (component tier): every cadence, scope, routine, and garden
proposal write publishes one ``garden-changed`` frame naming the record, its project, and the writer once it committed,
and a write that changed nothing publishes none. A garden run is a chunk, so its start and end publish
``chunk-changed`` frames naming the run's chunk and project — a real hub app driven through ``TestClient``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.support.scaffolding import (
    HubHarness,
    build_hub,
    claim_route,
    default_project,
    emitted_events,
    hub_store_connections,
    project_record,
)
from winter_fleet.foundation.events.broker import Event
from winter_fleet.foundation.hub_event_types import HubEventType
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.hub.events.project_lens import ProjectLens
from winter_fleet.hub.store.internal.finding_store import FindingStore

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


@pytest.fixture
def hub(tmp_path: Path) -> HubHarness:
    return build_hub(tmp_path)


def _latest(hub: HubHarness) -> int:
    events = emitted_events(hub)
    return int(events[-1]["id"]) if events else 0


def _frames(hub: HubHarness, since: int, event: str = HubEventType.GARDEN_CHANGED) -> list[dict[str, Any]]:
    return [json.loads(e["data"]) for e in emitted_events(hub, since=since) if e["event"] == event]


def _ok(resp: Any, status: int) -> dict[str, Any]:
    assert resp.status_code == status, resp.text
    return resp.json()


def _routine(hub: HubHarness) -> dict[str, Any]:
    _ok(hub.client.post("/api/graphs", json={"definition_yaml": _GRAPH}), 201)
    body = {"slug": "gardening", "name": "gardening", "graph_name": "alpha", "default_scope_slug": "blizzard"}
    return _ok(hub.client.post(f"/api/projects/{default_project(hub.engine)}/routines", json=body), 201)


def test_each_cadence_write_publishes_one_frame_and_a_no_op_none(hub: HubHarness) -> None:
    project = default_project(hub.engine)
    since = _latest(hub)
    cadence = _ok(hub.client.post(f"/api/projects/{project}/cadences", json={"slug": "evening", "spacing": "10d"}), 201)
    cadence_id = cadence["cadence_id"]
    _ok(hub.client.patch(f"/api/cadences/{cadence_id}", json={"name": "Evening"}), 200)
    _ok(hub.client.patch(f"/api/cadences/{cadence_id}", json={"name": "Evening"}), 200)
    _ok(hub.client.post(f"/api/cadences/{cadence_id}/retire", json={}), 202)
    _ok(hub.client.post(f"/api/cadences/{cadence_id}/retire", json={}), 202)
    _ok(hub.client.post(f"/api/cadences/{cadence_id}/enable", json={}), 202)

    frames = _frames(hub, since)

    assert [f["kind"] for f in frames] == ["cadence-created", "cadence-edited", "cadence-retired", "cadence-enabled"]
    assert {(f["subject_id"], f["project_id"]) for f in frames} == {(cadence_id, project)}
    assert all(f["by"] for f in frames)


def test_each_scope_write_publishes_one_frame(hub: HubHarness) -> None:
    project = default_project(hub.engine)
    since = _latest(hub)
    _ok(hub.client.post(f"/api/projects/{project}/scopes", json={"slug": "docs"}), 201)
    _ok(hub.client.post(f"/api/projects/{project}/scopes", json={"slug": "docs"}), 201)  # onto the held scope
    _ok(hub.client.patch(f"/api/projects/{project}/scopes/docs", json={"description": "the docs"}), 200)
    _ok(hub.client.patch(f"/api/projects/{project}/scopes/docs", json={"description": "the docs"}), 200)
    _ok(hub.client.post(f"/api/projects/{project}/scopes/docs/retire", json={}), 202)
    _ok(hub.client.post(f"/api/projects/{project}/scopes/docs/enable", json={}), 202)

    frames = _frames(hub, since)

    assert [f["kind"] for f in frames] == ["scope-created", "scope-edited", "scope-retired", "scope-enabled"]
    assert {(f["subject_id"], f["project_id"]) for f in frames} == {("docs", project)}


def test_each_routine_write_publishes_one_frame(hub: HubHarness) -> None:
    project = default_project(hub.engine)
    since = _latest(hub)
    routine = _routine(hub)
    routine_id = routine["routine_id"]
    _ok(hub.client.patch(f"/api/routines/{routine_id}", json={"name": "Gardening"}), 200)
    _ok(hub.client.post(f"/api/routines/{routine_id}/retire", json={}), 202)
    _ok(hub.client.post(f"/api/routines/{routine_id}/retire", json={}), 202)
    _ok(hub.client.post(f"/api/routines/{routine_id}/enable", json={}), 202)

    frames = [f for f in _frames(hub, since) if f["kind"].startswith("routine-")]

    assert [f["kind"] for f in frames] == ["routine-created", "routine-edited", "routine-retired", "routine-enabled"]
    assert {(f["subject_id"], f["project_id"]) for f in frames} == {(routine_id, project)}


def test_filing_editing_and_closing_a_proposal_each_publish_a_frame(hub: HubHarness) -> None:
    project = default_project(hub.engine)
    since = _latest(hub)
    filed = _ok(
        hub.client.post(f"/api/projects/{project}/garden-proposals", json={"title": "t", "class": "c", "body": "b"}),
        201,
    )
    other = _ok(
        hub.client.post(f"/api/projects/{project}/garden-proposals", json={"title": "u", "class": "c", "body": "b"}),
        201,
    )
    _ok(hub.client.patch(f"/api/garden-proposals/{filed['proposal_id']}", json={"title": "t2"}), 200)
    _ok(hub.client.post(f"/api/garden-proposals/{filed['proposal_id']}/pass", json={"reason": "seen"}), 200)
    _ok(hub.client.post(f"/api/garden-proposals/{other['proposal_id']}/accept", json={"mint_work_item": False}), 200)

    frames = _frames(hub, since)

    assert [(f["kind"], f["subject_id"]) for f in frames] == [
        ("proposal-filed", filed["proposal_id"]),
        ("proposal-filed", other["proposal_id"]),
        ("proposal-edited", filed["proposal_id"]),
        ("proposal-passed", filed["proposal_id"]),
        ("proposal-accepted", other["proposal_id"]),
    ]
    assert {f["project_id"] for f in frames} == {project}
    assert all(f["by"] for f in frames)


def test_a_refused_write_publishes_nothing(hub: HubHarness) -> None:
    project = default_project(hub.engine)
    since = _latest(hub)

    _ok(hub.client.post(f"/api/projects/{project}/cadences", json={"slug": "evening"}), 422)

    assert _frames(hub, since) == []


def test_a_garden_runs_start_and_end_publish_chunk_frames_naming_its_project(hub: HubHarness) -> None:
    project = default_project(hub.engine)
    routine = _routine(hub)
    since = _latest(hub)

    run = _ok(hub.client.post(f"/api/routines/{routine['routine_id']}/run", json={}), 201)
    claim_route(hub, run["chunk_id"])
    _ok(hub.client.post(f"/api/chunks/{run['chunk_id']}/stop", json={"by": "operator"}), 202)

    frames = [f for f in _frames(hub, since, HubEventType.CHUNK_CHANGED) if f["chunk_id"] == run["chunk_id"]]

    causes = [f.get("cause") for f in frames]
    assert causes[0] == "minted"
    assert "claimed" in causes
    assert frames[-1]["terminal"] is True
    assert {f["project_id"] for f in frames} == {project}


async def test_a_lensed_stream_sends_a_garden_frame_only_to_its_project() -> None:
    async def served() -> frozenset[str]:
        return frozenset()

    lens = ProjectLens("prj_a", frozenset(), served)

    def frame(project_id: str) -> Event:
        data = {"kind": "cadence-edited", "subject_id": "cad_1", "project_id": project_id}
        return Event(id=1, type=HubEventType.GARDEN_CHANGED, data=json.dumps(data), cursor="c")

    assert await lens.admits(frame("prj_a")) is True
    assert await lens.admits(frame("prj_b")) is False


def _project_slug(hub: HubHarness) -> str:
    return project_record(hub, default_project(hub.engine)).slug


def _apply(hub: HubHarness, **sections: Any) -> dict[str, Any]:
    return _ok(hub.client.post("/api/config/apply", json={"version": 3, **sections}), 200)


def test_a_config_apply_publishes_a_frame_per_gardening_record_it_writes_and_none_for_one_it_leaves(
    hub: HubHarness,
) -> None:
    project, slug = default_project(hub.engine), _project_slug(hub)
    _ok(hub.client.post("/api/graphs", json={"definition_yaml": _GRAPH}), 201)
    scopes = [{"slug": "core", "description": "the core", "project": slug}]
    routines = [{"slug": "sweep", "graph_name": "alpha", "default_scope_slug": "core", "project": slug}]
    cadences = [{"slug": "evening", "project": slug, "spacing": "10d", "chores": [{"key": "n", "routine": "sweep"}]}]
    since = _latest(hub)

    _apply(hub, scopes=scopes, routines=routines, cadences=cadences)
    created = _frames(hub, since)
    since = _latest(hub)
    _apply(hub, scopes=scopes, routines=routines, cadences=cadences)
    unchanged = _frames(hub, since)
    since = _latest(hub)
    _apply(hub, cadences=[{**cadences[0], "spacing": "5d"}], scopes=[{**scopes[0], "description": "the kernel"}])
    edited = _frames(hub, since)

    assert [f["kind"] for f in created] == ["scope-created", "routine-created", "cadence-created"]
    assert {f["project_id"] for f in created} == {project}
    cadence_id = next(f["subject_id"] for f in created if f["kind"] == "cadence-created")
    assert next(f["subject_id"] for f in created if f["kind"] == "scope-created") == "core"
    assert unchanged == []
    assert sorted((f["kind"], f["subject_id"]) for f in edited) == [
        ("cadence-edited", cadence_id),
        ("scope-edited", "core"),
    ]


def test_a_config_apply_re_enabling_a_retired_cadence_publishes_its_enable(hub: HubHarness) -> None:
    slug = _project_slug(hub)
    cadence = {"slug": "evening", "project": slug, "spacing": "10d"}
    _apply(hub, cadences=[cadence])
    cadence_id = _frames(hub, 0)[-1]["subject_id"]
    _ok(hub.client.post(f"/api/cadences/{cadence_id}/retire", json={}), 202)
    since = _latest(hub)

    _apply(hub, cadences=[cadence])

    assert [(f["kind"], f["subject_id"]) for f in _frames(hub, since)] == [("cadence-enabled", cadence_id)]


def test_a_dry_run_apply_publishes_nothing(hub: HubHarness) -> None:
    since = _latest(hub)

    resp = hub.client.post(
        "/api/config/apply",
        params={"dry_run": True},
        json={"version": 3, "cadences": [{"slug": "evening", "project": _project_slug(hub), "spacing": "10d"}]},
    )

    assert resp.status_code == 200, resp.text
    assert _frames(hub, since) == []


def test_linking_and_unlinking_a_routine_scope_each_publish_a_routine_edit(hub: HubHarness) -> None:
    project = default_project(hub.engine)
    routine_id = _routine(hub)["routine_id"]
    _ok(hub.client.post(f"/api/projects/{project}/scopes", json={"slug": "docs"}), 201)
    since = _latest(hub)

    assert hub.client.put(f"/api/routines/{routine_id}/scopes/docs").status_code == 204
    assert hub.client.put(f"/api/routines/{routine_id}/scopes/docs").status_code == 204
    assert hub.client.delete(f"/api/routines/{routine_id}/scopes/docs").status_code == 204
    assert hub.client.delete(f"/api/routines/{routine_id}/scopes/docs").status_code == 204

    frames = _frames(hub, since)

    assert [(f["kind"], f["subject_id"], f["project_id"]) for f in frames] == [
        ("routine-edited", routine_id, project),
        ("routine-edited", routine_id, project),
    ]


def test_attaching_and_detaching_a_proposals_findings_each_publish_a_proposal_edit(hub: HubHarness) -> None:
    project = default_project(hub.engine)
    _routine(hub)  # its default scope is the finding's
    FindingStore(hub_store_connections(hub.engine)).add(
        "fin_1",
        project_id=project,
        routine_name="gardening",
        scope_slug="blizzard",
        class_="stale-docstring",
        locus="a.py:1",
        summary="s",
        introduced=None,
        at=hub.clock.now(),
    )
    proposal = _ok(
        hub.client.post(f"/api/projects/{project}/garden-proposals", json={"title": "t", "class": "c", "body": "b"}),
        201,
    )
    proposal_id = proposal["proposal_id"]
    since = _latest(hub)

    _ok(hub.client.post(f"/api/garden-proposals/{proposal_id}/attach", json={"findings": ["fin_1"]}), 200)
    _ok(hub.client.post(f"/api/garden-proposals/{proposal_id}/detach", json={"findings": ["fin_1"]}), 200)

    frames = _frames(hub, since)

    assert [(f["kind"], f["subject_id"]) for f in frames] == [
        ("proposal-edited", proposal_id),
        ("proposal-edited", proposal_id),
    ]
    assert all(f["by"] for f in frames)


def test_retiring_an_urgency_publishes_an_edit_for_each_cadence_and_routine_it_clears(hub: HubHarness) -> None:
    project = default_project(hub.engine)
    _ok(hub.client.post("/api/urgencies", json={"slug": "soon", "name": "Soon", "color": "blue"}), 201)
    routine_id = _routine(hub)["routine_id"]
    _ok(hub.client.patch(f"/api/routines/{routine_id}", json={"default_urgency": "soon"}), 200)
    chores = [{"key": "n", "routine": "gardening", "urgency": "soon"}]
    cadence = _ok(
        hub.client.post(
            f"/api/projects/{project}/cadences", json={"slug": "evening", "spacing": "10d", "chores": chores}
        ),
        201,
    )
    since = _latest(hub)

    _ok(hub.client.post("/api/urgencies/soon/retire", json={}), 200)

    assert sorted((f["kind"], f["subject_id"], f["project_id"]) for f in _frames(hub, since)) == [
        ("cadence-edited", cadence["cadence_id"], project),
        ("routine-edited", routine_id, project),
    ]


def test_the_routine_window_reads_run_to_the_hubs_now_when_until_is_omitted(hub: HubHarness) -> None:
    routine = _routine(hub)
    since = "2026-01-01T00:00:00Z"
    project = default_project(hub.engine)

    trend = _ok(
        hub.client.get(
            "/api/routines/trend",
            params={"routine": "gardening", "since": since, "introduced_boundary": since, "project": project},
        ),
        200,
    )
    counts = _ok(hub.client.get("/api/routines/proposal-counts", params={"routine": "gardening", "since": since}), 200)
    sweeps = _ok(hub.client.get(f"/api/routines/{routine['routine_id']}/sweeps", params={"since": since}), 200)

    now = iso_utc(hub.clock.now())
    assert (trend["until"], counts["until"], sweeps["until"]) == (now, now, now)
