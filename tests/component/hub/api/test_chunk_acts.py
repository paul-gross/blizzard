"""Who did what to a chunk (component tier).

Every route that changes a chunk, its questions, decisions, dependencies, work items, or place in a queue records one
act in the change's own transaction, naming its verb, project, subject, person and how they came; a request that
changes nothing records none. The census holds the scenarios to every such route the hub mounts. ``GET
/api/chunks/{chunk_id}/acts`` lists a chunk's acts, newest first, each person by their current username."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from tests.support.gate_decisions import (
    _open_decision,  # pyright: ignore[reportPrivateUsage]  # shared test helper, imported from tests.support.gate_decisions
)
from tests.support.reach_seeds import seed_member_with, seed_role
from tests.support.route_classes import HUB_LEVEL, HUMAN
from tests.support.scaffolding import (
    build_hub,
    default_project,
    emitted_events,
    hub_scoped,
    ingest,
    make_ready,
    report_escalation,
    report_lease,
    runner_token,
    seed_project,
    seed_session,
    seed_user,
)
from winter_fleet.auth_core import Permission, Role
from winter_fleet.hub.config import AUTH_MODE_OAUTH
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal.act_store import ActStore

_RUNNER = "r7"


@dataclass(frozen=True)
class _Expected:
    """What one request's act names. ``subject`` is its id, or ``None`` when the request itself mints it."""

    kind: str
    verb: Permission
    subject_kind: str
    subject: str | None
    chunk_id: str | None


@dataclass(frozen=True)
class _Call:
    """One request ready to make, and the act it is to record."""

    method: str
    path: str
    body: dict[str, Any]
    expected: _Expected


class _World:
    """A hub ``ada``, an admin of its one tenant, is signed in to."""

    def __init__(self, tmp_path: Path) -> None:
        self.hub = build_hub(tmp_path, auth_mode=AUTH_MODE_OAUTH)
        self.user = seed_user(self.hub, username="ada", role=Role.ADMIN)
        self.hub.client.cookies.set("bz_session", seed_session(self.hub, self.user))
        self.project = default_project(self.hub.engine)
        self._refs = iter(range(1, 100))

    def ok(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        resp = self.hub.client.request(method, path, json=body)
        assert resp.status_code in (200, 201, 202), resp.text
        return resp.json()

    def resting(self) -> str:
        """A chunk minted after every one before it, so the order they rank in is the order they were made."""
        self.hub.clock.advance(timedelta(seconds=1))
        return ingest(self.hub, [{"source": "default", "ref": str(next(self._refs))}], promote=False)

    def ready(self) -> str:
        chunk_id = self.resting()
        make_ready(self.hub, chunk_id)
        return chunk_id

    def claimed(self) -> tuple[str, str]:
        """A chunk ``_RUNNER`` works, and the node it is at."""
        chunk_id = self.ready()
        claim = self.ok(
            "POST",
            "/api/fleet/routes",
            {"chunk_id": chunk_id, "runner_id": _RUNNER, "workspace_id": "w1", "environment_ids": ["e"]},
        )
        report_lease(self.hub, chunk_id, epoch=1, seq=1, runner_id=_RUNNER)
        return chunk_id, claim["envelope"]["node"]["node_id"]

    def question(self) -> tuple[str, dict[str, Any]]:
        """A chunk being worked, and a question its worker has not yet asked."""
        chunk_id, node_id = self.claimed()
        return chunk_id, {
            "question_id": "qn_1",
            "chunk_id": chunk_id,
            "node_id": node_id,
            "session_id": "sess-1",
            "runner_id": _RUNNER,
            "epoch": 1,
            "question": "Which API?",
            "options": [],
            "asked_at": "2026-07-13T00:00:00+00:00",
        }

    def item(self) -> tuple[str, str, str]:
        """A hub work item: its path, its id, and the chunk minted for it."""
        created = self.ok("POST", "/api/work-sources/hub/items", {"title": "fix it", "body": "b"})
        path = f"/api/work-sources/hub/items/{created['ref']}"
        with self.hub.engine.connect() as conn:
            item_id = conn.execute(
                hub_scoped(sa.select(s.work_items.c.work_item_id).where(s.work_items.c.ref == created["ref"]))
            ).scalar_one()
        return path, item_id, created["chunk_id"]

    def acts(self) -> list[sa.Row[Any]]:
        with self.hub.engine.connect() as conn:
            return list(conn.execute(hub_scoped(sa.select(s.acts).order_by(s.acts.c.at, s.acts.c.act_id))))

    def forget_acts(self) -> None:
        with self.hub.engine.begin() as conn:
            conn.execute(hub_scoped(sa.delete(s.acts)))

    def rows(self) -> dict[str, list[str]]:
        """Every row of every table, whole, so a row rewritten in place shows as well as one added."""
        with self.hub.engine.connect() as conn:
            return {
                table.name: sorted(repr(tuple(row)) for row in conn.execute(hub_scoped(sa.select(table))))
                for table in s.metadata.sorted_tables
            }


def _as_runner() -> dict[str, str]:
    """The headers ``_RUNNER`` calls the fleet with, once a claim has seeded it."""
    return {"Authorization": f"Bearer {runner_token(_RUNNER)}"}


def _on_chunk(kind: str, chunk_id: str | None, verb: Permission = Permission.CHUNK_CONTROL) -> _Expected:
    return _Expected(f"chunk.{kind}", verb, "chunk", chunk_id, chunk_id)


def _ingest(world: _World) -> _Call:
    world.resting()  # the tenant's first chunk mints its default graph ahead of its own unit
    expected = _on_chunk("ingest", None, Permission.CHUNK_INGEST)
    return _Call("POST", "/api/chunks", {"tokens": ["default:900"]}, expected)


def _requeue(world: _World) -> _Call:
    chunk_id, _ = world.claimed()
    world.hub.clock.advance(timedelta(minutes=1))
    ack = report_escalation(world.hub, chunk_id, epoch=1, seq=2, takeover_command="cd wd", runner_id=_RUNNER)
    assert ack["applied"] == [2], ack
    return _Call("POST", f"/api/chunks/{chunk_id}/requeues", {}, _on_chunk("requeue", chunk_id))


def _restart(world: _World) -> _Call:
    chunk_id = world.ready()
    return _Call("POST", f"/api/chunks/{chunk_id}/restart", {}, _on_chunk("restart", chunk_id))


def _detach(world: _World) -> _Call:
    chunk_id, _ = world.claimed()
    return _Call("POST", f"/api/chunks/{chunk_id}/detach", {}, _on_chunk("detach", chunk_id))


def _pause(world: _World) -> _Call:
    chunk_id = world.ready()
    return _Call("POST", f"/api/chunks/{chunk_id}/pause", {}, _on_chunk("pause", chunk_id))


def _resume(world: _World) -> _Call:
    chunk_id = world.ready()
    world.ok("POST", f"/api/chunks/{chunk_id}/pause", {})
    return _Call("POST", f"/api/chunks/{chunk_id}/resume", {}, _on_chunk("resume", chunk_id))


def _stop(world: _World) -> _Call:
    chunk_id = world.ready()
    return _Call("POST", f"/api/chunks/{chunk_id}/stop", {}, _on_chunk("stop", chunk_id))


def _complete(world: _World) -> _Call:
    chunk_id = world.ready()
    return _Call("POST", f"/api/chunks/{chunk_id}/complete", {}, _on_chunk("complete", chunk_id))


def _promote(world: _World) -> _Call:
    chunk_id = world.resting()
    return _Call("POST", f"/api/chunks/{chunk_id}/promote", {}, _on_chunk("promote", chunk_id))


def _demote(world: _World) -> _Call:
    chunk_id = world.ready()
    return _Call("POST", f"/api/chunks/{chunk_id}/demote", {}, _on_chunk("demote", chunk_id))


def _group(world: _World) -> _Call:
    survivor, folded = world.resting(), world.resting()
    body = {"merge_chunk_ids": [folded]}
    return _Call("POST", f"/api/chunks/{survivor}/group", body, _on_chunk("group", survivor))


def _edit(world: _World) -> _Call:
    chunk_id = world.resting()
    return _Call("PATCH", f"/api/chunks/{chunk_id}", {"default_effort": "high"}, _on_chunk("edit", chunk_id))


def _delete(world: _World) -> _Call:
    chunk_id = world.resting()
    return _Call("DELETE", f"/api/chunks/{chunk_id}", {}, _on_chunk("delete", chunk_id))


def _declare(world: _World) -> _Call:
    dependent, prerequisite = world.resting(), world.resting()
    expected = _Expected("dependency.declare", Permission.CHUNK_CONTROL, "dependency", None, dependent)
    body = {"prerequisite_chunk_id": prerequisite}
    return _Call("POST", f"/api/chunks/{dependent}/dependencies", body, expected)


def _release(world: _World) -> _Call:
    declared = _declare(world)
    edge = world.ok(declared.method, declared.path, declared.body)
    chunk_id = declared.expected.chunk_id
    expected = _Expected("dependency.release", Permission.CHUNK_CONTROL, "dependency", edge["dependency_id"], chunk_id)
    return _Call("POST", f"{declared.path}/release", declared.body, expected)


def _ask(world: _World) -> _Call:
    chunk_id, question = world.question()
    expected = _Expected("question.ask", Permission.QUESTION_ANSWER, "question", "qn_1", chunk_id)
    return _Call("POST", "/api/questions", question, expected)


def _answer(world: _World) -> _Call:
    chunk_id, question = world.question()
    world.ok("POST", "/api/questions", question)
    expected = _Expected("question.answer", Permission.QUESTION_ANSWER, "question", "qn_1", chunk_id)
    return _Call("POST", "/api/questions/qn_1/answers", {"answer": "rest"}, expected)


def _resolve(world: _World) -> _Call:
    decision_id = _open_decision(world.hub)
    with world.hub.engine.connect() as conn:
        chunk_id = conn.execute(
            hub_scoped(sa.select(s.decisions.c.chunk_id).where(s.decisions.c.decision_id == decision_id))
        ).scalar_one()
    expected = _Expected("decision.resolve", Permission.GATE_RESOLVE, "decision", decision_id, chunk_id)
    return _Call("POST", f"/api/decisions/{decision_id}/resolutions", {"choice": "approve"}, expected)


def _replace(path: str, list_: str, mint: Callable[[_World], str]) -> Callable[[_World], _Call]:
    def call(world: _World) -> _Call:
        first, second = mint(world), mint(world)
        expected = _Expected("queue.reorder", Permission.QUEUE_REORDER, "queue", list_, None)
        return _Call("PUT", path, {"chunk_ids": [second, first]}, expected)

    return call


def _move(path: str, mint: Callable[[_World], str], where: dict[str, Any]) -> Callable[[_World], _Call]:
    def call(world: _World) -> _Call:
        mint(world)
        last = mint(world)
        expected = _on_chunk("reorder", last, Permission.QUEUE_REORDER)
        return _Call("POST", path, {"chunk_id": last, **where}, expected)

    return call


def _create_item(world: _World) -> _Call:
    world.item()  # the tenant's first item starts its default graph and its refs ahead of its own unit
    expected = _Expected("work_item.create", Permission.CHUNK_INGEST, "work_item", None, None)
    return _Call("POST", "/api/work-sources/hub/items", {"title": "fix it", "body": "b"}, expected)


def _edit_item(world: _World) -> _Call:
    path, item_id, chunk_id = world.item()
    expected = _Expected("work_item.edit", Permission.CHUNK_CONTROL, "work_item", item_id, chunk_id)
    return _Call("PATCH", path, {"title": "fix it well"}, expected)


def _withdraw_item(world: _World) -> _Call:
    path, _, chunk_id = world.item()
    return _Call("DELETE", path, {}, _on_chunk("delete", chunk_id))


_FRONT = {"placement": {"kind": "front"}}

#: A request that changes something at each route, by the route.
_CALLS: dict[tuple[str, str], Callable[[_World], _Call]] = {
    ("POST", "/api/chunks"): _ingest,
    ("POST", "/api/chunks/{chunk_id}/requeues"): _requeue,
    ("POST", "/api/chunks/{chunk_id}/restart"): _restart,
    ("POST", "/api/chunks/{chunk_id}/detach"): _detach,
    ("POST", "/api/chunks/{chunk_id}/pause"): _pause,
    ("POST", "/api/chunks/{chunk_id}/resume"): _resume,
    ("POST", "/api/chunks/{chunk_id}/stop"): _stop,
    ("POST", "/api/chunks/{chunk_id}/complete"): _complete,
    ("POST", "/api/chunks/{chunk_id}/promote"): _promote,
    ("POST", "/api/chunks/{chunk_id}/demote"): _demote,
    ("POST", "/api/chunks/{chunk_id}/group"): _group,
    ("POST", "/api/chunks/{chunk_id}/dependencies"): _declare,
    ("POST", "/api/chunks/{chunk_id}/dependencies/release"): _release,
    ("PATCH", "/api/chunks/{chunk_id}"): _edit,
    ("DELETE", "/api/chunks/{chunk_id}"): _delete,
    ("POST", "/api/questions"): _ask,
    ("POST", "/api/questions/{question_id}/answers"): _answer,
    ("POST", "/api/decisions/{decision_id}/resolutions"): _resolve,
    ("PUT", "/api/queue"): _replace("/api/queue", "ready", _World.ready),
    ("POST", "/api/queue/position"): _move("/api/queue/position", _World.ready, {"after_chunk_id": None}),
    ("POST", "/api/queue/placement"): _move("/api/queue/placement", _World.ready, _FRONT),
    ("PUT", "/api/backlog"): _replace("/api/backlog", "not_ready", _World.resting),
    ("POST", "/api/backlog/position"): _move("/api/backlog/position", _World.resting, {"after_chunk_id": None}),
    ("POST", "/api/backlog/placement"): _move("/api/backlog/placement", _World.resting, _FRONT),
    ("POST", "/api/work-sources/{source}/items"): _create_item,
    ("PATCH", "/api/work-sources/{source}/items/{ref}"): _edit_item,
    ("DELETE", "/api/work-sources/{source}/items/{ref}"): _withdraw_item,
}

#: The verbs a chunk, its questions, decisions, dependencies, work items and queue order are changed under.
_CHUNK_VERBS = {
    Permission.CHUNK_CONTROL,
    Permission.CHUNK_INGEST,
    Permission.QUEUE_REORDER,
    Permission.QUESTION_ANSWER,
    Permission.GATE_RESOLVE,
}

#: Mutating routes under those verbs that record no act yet, each with why.
_RECORDS_NONE = {
    ("POST", "/api/routines/{routine_id}/run"): "a routine's run is the garden's act, and the garden records none yet",
}

_ROUTES = pytest.mark.parametrize("route", list(_CALLS), ids=[f"{method} {path}" for method, path in _CALLS])


def test_every_mutating_route_under_a_chunk_verb_has_a_call_that_records_its_act() -> None:
    mutating = {
        route
        for route, verb in HUMAN.items()
        if route[0] != "GET" and route not in HUB_LEVEL and verb in _CHUNK_VERBS and route not in _RECORDS_NONE
    }
    assert set(_CALLS) == mutating


@_ROUTES
def test_each_route_records_one_act_of_its_own(tmp_path: Path, route: tuple[str, str]) -> None:
    world = _World(tmp_path)
    call = _CALLS[route](world)
    world.forget_acts()

    answered = world.ok(call.method, call.path, call.body)

    [act] = world.acts()
    expected = call.expected
    assert (act.kind, act.verb, act.project_id, act.subject_kind) == (
        expected.kind,
        str(expected.verb),
        world.project,
        expected.subject_kind,
    )
    minted = expected.subject is None
    if minted:
        assert act.chunk_id == (expected.chunk_id or answered["chunk_id"])
    else:
        assert (act.subject_id, act.chunk_id) == (expected.subject, expected.chunk_id)
    assert act.subject_name
    assert (act.user_id, act.identity_id, act.via, act.via_id, act.via_name) == (
        world.user.user_id,
        None,
        "session",
        None,
        None,
    )


#: What a failed request still leaves: an item's ref is allocated ahead of its unit, and a failed mint burns it.
_BURNED = {("POST", "/api/work-sources/{source}/items"): {"work_item_sequence"}}


@_ROUTES
def test_a_change_whose_unit_fails_leaves_neither_the_change_nor_its_act(
    tmp_path: Path, route: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _World(tmp_path)
    call = _CALLS[route](world)
    record = ActStore.record

    def record_then_fail(self: ActStore, act: Any, *, transaction: Any) -> None:
        record(self, act, transaction=transaction)
        raise RuntimeError("the unit fails")

    before = world.rows()
    monkeypatch.setattr(ActStore, "record", record_then_fail)
    with pytest.raises(RuntimeError, match="the unit fails"):
        world.hub.client.request(call.method, call.path, json=call.body)

    after = world.rows()
    assert {name for name in after if after[name] != before[name]} == _BURNED.get(route, set())


#: The routes whose request, made a second time, is answered and changes nothing.
_REPEATABLE = (
    ("POST", "/api/chunks/{chunk_id}/pause"),
    ("POST", "/api/chunks/{chunk_id}/resume"),
    ("POST", "/api/chunks/{chunk_id}/complete"),
    ("POST", "/api/chunks/{chunk_id}/promote"),
    ("POST", "/api/chunks/{chunk_id}/demote"),
    ("POST", "/api/chunks/{chunk_id}/dependencies"),
    ("PATCH", "/api/chunks/{chunk_id}"),
    ("POST", "/api/questions"),
    ("PUT", "/api/queue"),
    ("POST", "/api/queue/position"),
    ("POST", "/api/queue/placement"),
    ("PUT", "/api/backlog"),
    ("POST", "/api/backlog/position"),
    ("POST", "/api/backlog/placement"),
    ("PATCH", "/api/work-sources/{source}/items/{ref}"),
)


@pytest.mark.parametrize("route", _REPEATABLE, ids=[f"{method} {path}" for method, path in _REPEATABLE])
def test_a_repeat_that_changes_nothing_records_nothing(tmp_path: Path, route: tuple[str, str]) -> None:
    world = _World(tmp_path)
    call = _CALLS[route](world)
    world.ok(call.method, call.path, call.body)
    before = world.rows()
    world.hub.clock.advance(timedelta(minutes=1))

    world.ok(call.method, call.path, call.body)

    after = world.rows()
    assert {name for name in after if after[name] != before[name]} == set()


@pytest.mark.parametrize("verb", ["pause", "resume"])
def test_a_repeated_pause_or_resume_sends_no_live_update(tmp_path: Path, verb: str) -> None:
    world = _World(tmp_path)
    chunk_id = world.ready()
    world.ok("POST", f"/api/chunks/{chunk_id}/pause", {})
    world.ok("POST", f"/api/chunks/{chunk_id}/{verb}", {})
    before = len(emitted_events(world.hub))

    world.ok("POST", f"/api/chunks/{chunk_id}/{verb}", {})

    assert len(emitted_events(world.hub)) == before


@pytest.mark.parametrize("scenario", [_answer, _resolve], ids=["answer", "resolution"])
def test_one_that_loses_to_an_earlier_one_records_nothing(tmp_path: Path, scenario: Callable[[_World], _Call]) -> None:
    world = _World(tmp_path)
    call = scenario(world)
    world.ok(call.method, call.path, call.body)
    before = world.acts()

    assert world.hub.client.request(call.method, call.path, json=call.body).status_code == 409

    assert world.acts() == before


def test_a_group_that_folds_nothing_records_nothing(tmp_path: Path) -> None:
    world = _World(tmp_path)
    chunk_id = world.resting()
    before = world.acts()

    world.ok("POST", f"/api/chunks/{chunk_id}/group", {"merge_chunk_ids": [chunk_id]})

    assert world.acts() == before


def test_a_withdrawn_item_no_chunk_holds_records_the_withdrawal(tmp_path: Path) -> None:
    world = _World(tmp_path)
    path, item_id, chunk_id = world.item()
    world.ok("POST", f"/api/chunks/{chunk_id}/stop", {})
    world.forget_acts()

    world.ok("DELETE", path, {})

    [act] = world.acts()
    assert (act.kind, act.subject_id, act.subject_name, act.chunk_id) == ("work_item.withdraw", item_id, "fix it", None)


def test_a_runner_s_own_pause_and_resume_record_the_runner_and_no_person(tmp_path: Path) -> None:
    world = _World(tmp_path)
    chunk_id, _ = world.claimed()
    world.forget_acts()

    for verb in ("pause", "pause", "resume", "resume"):
        resp = world.hub.client.post(f"/api/fleet/chunks/{chunk_id}/{verb}", headers=_as_runner())
        assert resp.status_code == 202, resp.text
        world.hub.clock.advance(timedelta(minutes=1))

    acts = world.acts()
    assert [act.kind for act in acts] == ["chunk.pause", "chunk.resume"]
    assert {(act.user_id, act.via) for act in acts} == {(None, "runner")}
    assert {act.via_id for act in acts} == {_RUNNER}
    assert all(act.via_name for act in acts)


# -- the list --------------------------------------------------------------------------------------------------


def test_the_list_shows_who_paused_and_who_resumed_by_their_current_names(tmp_path: Path) -> None:
    world = _World(tmp_path)
    hub = world.hub
    chunk_id = world.ready()
    project = world.project
    control = seed_member_with(
        hub, "grace", {project: seed_role(hub, [Permission.FLEET_VIEW, Permission.CHUNK_CONTROL])}
    )
    hub.clock.advance(timedelta(minutes=1))
    world.ok("POST", f"/api/chunks/{chunk_id}/pause", {})
    hub.clock.advance(timedelta(minutes=1))
    hub.client.cookies.clear()
    assert hub.client.post(f"/api/chunks/{chunk_id}/resume", json={}, headers=control).status_code == 202
    with hub.engine.begin() as conn:
        conn.execute(sa.update(s.users).where(s.users.c.id == world.user.user_id).values(username="countess"))

    page = hub.client.get(f"/api/chunks/{chunk_id}/acts", headers=control).json()

    newest = [(entry["kind"], entry["person"]["name"]) for entry in page["entries"][:2]]
    assert newest == [("chunk.resume", "grace"), ("chunk.pause", "countess")]
    paused = page["entries"][1]
    assert paused == {
        "act_id": paused["act_id"],
        "at": paused["at"],
        "kind": "chunk.pause",
        "verb": "chunk:control",
        "subject": {"kind": "chunk", "id": chunk_id, "name": chunk_id},
        "person": {"user_id": world.user.user_id, "name": "countess"},
        "identity": None,
        "via": "session",
        "via_name": None,
    }
    assert page["next_cursor"] is None


def test_the_list_pages_newest_first_and_refuses_a_cursor_it_never_gave(tmp_path: Path) -> None:
    world = _World(tmp_path)
    chunk_id, other = world.ready(), world.ready()
    for verb in ("pause", "resume", "pause"):  # all at one instant, so the id breaks the tie
        world.ok("POST", f"/api/chunks/{chunk_id}/{verb}", {})
    path = f"/api/chunks/{chunk_id}/acts"
    whole = world.ok("GET", path)["entries"]
    assert len(whole) == 5

    seen: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        page = world.ok("GET", f"{path}?limit=2" + (f"&cursor={cursor}" if cursor else ""))
        seen += page["entries"]
        cursor = page["next_cursor"]
        if cursor is None:
            break
        assert cursor == page["entries"][-1]["act_id"]

    assert seen == whole
    elsewhere = world.ok("GET", f"/api/chunks/{other}/acts")["entries"][0]["act_id"]
    for unknown in ("act_nope", elsewhere):
        assert world.hub.client.get(f"{path}?cursor={unknown}").status_code == 422


def test_the_list_is_missing_for_a_chunk_the_caller_cannot_see(tmp_path: Path) -> None:
    world = _World(tmp_path)
    hub = world.hub
    chunk_id = world.ready()
    beta = seed_project(hub.engine, "beta")
    outsider = seed_member_with(hub, "outsider", {beta: seed_role(hub, [Permission.FLEET_VIEW])})
    hub.client.cookies.clear()

    hidden = hub.client.get(f"/api/chunks/{chunk_id}/acts", headers=outsider)
    unknown = hub.client.get("/api/chunks/ch_nope/acts", headers=outsider)

    assert (hidden.status_code, unknown.status_code) == (404, 404)
    assert hidden.json()["type"] == unknown.json()["type"]


def test_the_list_leaves_out_an_act_on_something_of_a_project_the_caller_cannot_see(tmp_path: Path) -> None:
    world = _World(tmp_path)
    hub = world.hub
    chunk_id = world.ready()
    beta = seed_project(hub.engine, "beta")
    with hub.engine.begin() as conn:
        act = conn.execute(hub_scoped(sa.select(s.acts).limit(1))).mappings().one()
        hidden = {**act, "act_id": "act_hidden", "project_id": beta, "subject_name": "beta's own"}
        conn.execute(hub_scoped(sa.insert(s.acts).values(hidden)))
    viewer = seed_role(hub, [Permission.FLEET_VIEW])
    everywhere = seed_member_with(hub, "wide", {None: viewer})
    in_project = seed_member_with(hub, "narrow", {world.project: viewer})
    hub.client.cookies.clear()
    path = f"/api/chunks/{chunk_id}/acts"

    def listed(headers: dict[str, str]) -> set[str]:
        return {entry["act_id"] for entry in hub.client.get(path, headers=headers).json()["entries"]}

    assert listed(everywhere) - listed(in_project) == {"act_hidden"}
    assert listed(in_project) == {row.act_id for row in world.acts()} - {"act_hidden"}
    assert hub.client.get(f"{path}?cursor=act_hidden", headers=in_project).status_code == 422


def test_a_runner_s_name_is_shown_only_with_the_tenant_wide_view(tmp_path: Path) -> None:
    world = _World(tmp_path)
    hub = world.hub
    chunk_id, _ = world.claimed()
    hub.clock.advance(timedelta(minutes=1))
    assert hub.client.post(f"/api/fleet/chunks/{chunk_id}/pause", headers=_as_runner()).status_code == 202
    viewer = seed_role(hub, [Permission.FLEET_VIEW])
    everywhere = seed_member_with(hub, "wide", {None: viewer})
    in_project = seed_member_with(hub, "narrow", {world.project: viewer})
    hub.client.cookies.clear()

    def newest(headers: dict[str, str]) -> dict[str, Any]:
        return hub.client.get(f"/api/chunks/{chunk_id}/acts", headers=headers).json()["entries"][0]

    assert newest(everywhere)["via"] == newest(in_project)["via"] == "runner"
    assert newest(everywhere)["person"] is None
    assert newest(everywhere)["via_name"]
    assert newest(in_project)["via_name"] is None
