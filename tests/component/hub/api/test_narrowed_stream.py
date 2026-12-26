"""The event stream of a member who does not see the whole tenant, and the projects every frame is routed by.

Two projects stand side by side, ``blizzard`` and ``winter``, and the member views ``winter`` alone. Each stream is
opened through the route and read once its broker's close, or a change to what its viewer reaches, has ended it."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx2
import pytest

from tests.support.reach_seeds import builtin_role, seed_member_with
from tests.support.scaffolding import (
    FakeWorkSource,
    HubHarness,
    build_hub,
    default_project,
    default_tenant,
    link_project,
    parse_sse_frames,
    seed_fake_work_sources,
    seed_grant,
    seed_project,
    seed_session,
    seed_user,
)
from winter_fleet.auth_core import Role
from winter_fleet.foundation.event_log import EventLogSeverity
from winter_fleet.foundation.events.broker import TENANT_ONLY, Touches
from winter_fleet.foundation.hub_event_types import FlowChangeKind, HubEventType
from winter_fleet.hub.auth.hashing import SessionId
from winter_fleet.hub.auth.memberships import TenantMembers
from winter_fleet.hub.auth.models import ResolvedIdentity
from winter_fleet.hub.auth.reach import EVERY_VERB
from winter_fleet.hub.auth.service import AuthService
from winter_fleet.hub.auth.sessions import IReadSessionRepository
from winter_fleet.hub.config import AUTH_MODE_OAUTH
from winter_fleet.hub.events.broker import EventBroker

_VIEWER = "viewer"


@dataclass(frozen=True)
class World:
    hub: HubHarness
    admin: dict[str, str]
    viewer: dict[str, str]
    blizzard: str
    winter: str

    @property
    def events(self) -> EventBroker:
        return self.hub.default_adapter(EventBroker)

    def post(self, path: str, body: dict[str, Any] | None = None, *, status: int = 202) -> Any:
        return self._ok(self.hub.client.post(path, json=body or {}, headers=self.admin), status)

    def chunk(self, token: str, project: str, *, ready: bool = True, urgency: str = "standard") -> str:
        body = {"tokens": [token], "project": project, "urgency": urgency}
        chunk_id = self.post("/api/chunks", body, status=201)["chunk_id"]
        if ready:
            self.post(f"/api/chunks/{chunk_id}/promote")
        return chunk_id

    def stream(
        self,
        during: Callable[[], object] = lambda: None,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, str] | None = None,
    ) -> list[dict[str, str]]:
        """The frames a stream sends while ``during`` runs, its replay included, read to its end."""
        broker = self.events
        with ThreadPoolExecutor(max_workers=1) as pool:
            opened = pool.submit(
                self.hub.client.get, "/api/events/stream", headers=self.viewer | (headers or {}), params=params
            )
            try:
                deadline = time.monotonic() + 5.0
                while broker.subscriber_count() < 1:
                    assert time.monotonic() < deadline and not opened.done(), "the stream never opened"
                    time.sleep(0.01)
                during()
            finally:
                broker.close()
            response = opened.result(timeout=5.0)
        assert response.status_code == 200, response.text
        return parse_sse_frames(response.text)

    @staticmethod
    def _ok(response: httpx2.Response, status: int) -> Any:
        assert response.status_code == status, response.text
        return response.json()


@pytest.fixture
def world(tmp_path: Path) -> World:
    hub = build_hub(
        tmp_path, auth_mode=AUTH_MODE_OAUTH, work_sources={n: FakeWorkSource(name=n) for n in ("b", "w")}, link=False
    )
    seed_fake_work_sources(hub.engine, ("b", "w"), tmp_path=tmp_path, link=False)
    blizzard = default_project(hub.engine)
    winter = seed_project(hub.engine, "winter")
    link_project(hub.engine, project=blizzard, source="b")
    link_project(hub.engine, project=winter, source="w")
    admin = seed_user(hub, username="root", role=Role.SUPERUSER)
    return World(
        hub,
        {"Cookie": f"bz_session={seed_session(hub, admin)}"},
        seed_member_with(hub, _VIEWER, {winter: builtin_role(hub, Role.GUEST)}),
        blizzard,
        winter,
    )


def _touched(world: World, *, since: int) -> list[tuple[str, Touches]]:
    return [(event.type, event.touches) for event in world.events.replay_since(since)]


def _publish_one_of_each_kind(broker: EventBroker, project: str) -> None:
    broker.publish_chunk_changed(
        "ch_1", "running", runner_id="rn_1", runner_name="r-one", key="route_created:7", project_id=project
    )
    broker.publish_question_asked("ch_1", "qn_1", key="questions:7", project_id=project)
    broker.publish_question_answered("ch_1", "qn_1", key="question_answers:7", project_id=project)
    broker.publish_decision_opened("ch_1", "dec_1", key="decisions:7", project_id=project)
    broker.publish_decision_resolved("ch_1", "dec_1", key="decisions:7", project_id=project)
    broker.publish_queue_changed([project])
    broker.publish_flow_changed(
        "fl_1", kind=FlowChangeKind.LANDED, submission_id="sub_1", chunk_id="ch_1", project_id=project
    )
    broker.publish_garden_changed("cad_1", kind="cadence-edited", project_id=project)
    broker.publish_event_logged(
        severity=EventLogSeverity.INFO,
        kind="attempt-failed",
        chunk_id="ch_1",
        runner_id="rn_1",
        runner_name="r-one",
        key="event_log:7",
        project_id=project,
    )
    broker.publish_event_logged(
        severity=EventLogSeverity.INFO, kind="runner.registered", chunk_id=None, runner_id="rn_1", project_id=project
    )
    broker.publish_runner_changed("rn_1", kind="heartbeat")
    broker.publish_host_changed("hst_1", kind="reported")


def test_each_frame_type_touches_its_chunks_or_records_project_or_the_tenant_alone() -> None:
    broker = EventBroker()

    _publish_one_of_each_kind(broker, "proj_1")
    broker.publish_chunk_changed("ch_gone", "ready", cause="deleted", gone_from="proj_1")
    broker.publish_chunk_changed("ch_unknown", "ready")
    broker.publish_queue_changed(["proj_1", None, "proj_2"])

    [*kinds, gone, unknown, several] = broker.snapshot()
    routed = {(e.type, e.touches) for e in kinds}
    tenants_own = {HubEventType.RUNNER_CHANGED, HubEventType.HOST_CHANGED, HubEventType.EVENT_LOGGED}
    assert routed == {(t, frozenset({"proj_1"})) for t in HubEventType if t not in tenants_own} | {
        (HubEventType.EVENT_LOGGED, frozenset({"proj_1"})),
        *((t, TENANT_ONLY) for t in tenants_own),
    }
    assert gone.touches == frozenset({"proj_1"})
    assert "project_id" not in json.loads(gone.data)
    assert unknown.touches == TENANT_ONLY
    assert several.touches == frozenset({"proj_1", "proj_2"})


def test_a_narrowed_stream_is_sent_its_own_projects_frames_naming_no_number_and_no_runner(world: World) -> None:
    def during() -> None:
        _publish_one_of_each_kind(world.events, world.blizzard)
        _publish_one_of_each_kind(world.events, world.winter)

    _publish_one_of_each_kind(world.events, world.blizzard)
    _publish_one_of_each_kind(world.events, world.winter)
    frames = world.stream(during)

    once = [t.value for t in HubEventType if t not in (HubEventType.RUNNER_CHANGED, HubEventType.HOST_CHANGED)]
    assert sorted(f["event"] for f in frames) == sorted(once * 2), "one replayed and one live of each"
    for frame in frames:
        assert len(bytes.fromhex(frame["id"])) == 16
        payload = json.loads(frame["data"])
        assert "runner_name" not in payload and "key" not in payload
        assert payload.get("runner_id") is None
    assert len({f["id"] for f in frames}) == len(frames)
    logged = next(json.loads(f["data"]) for f in frames if f["event"] == HubEventType.EVENT_LOGGED)
    assert logged["runner_id"] is None, "a field the released payload always carries stays, empty"


def test_moving_one_projects_chunks_is_silent_to_anothers_viewer_until_theirs_move(world: World) -> None:
    b1, b2 = world.chunk("b:1", world.blizzard), world.chunk("b:2", world.blizzard)
    w1, w2 = world.chunk("w:1", world.winter), world.chunk("w:2", world.winter)
    joined = world.events.latest_id()

    def during() -> None:
        client, admin = world.hub.client, world.admin
        assert client.put("/api/queue", json={"chunk_ids": [b2, b1, w1, w2]}, headers=admin).status_code == 200
        assert client.put("/api/queue", json={"chunk_ids": [w1, w2, b2, b1]}, headers=admin).status_code == 200
        world.post(f"/api/chunks/{b1}/pause")
        world.post(f"/api/chunks/{b2}/demote")
        world.post(f"/api/chunks/{b2}/promote", {"to_top": True})
        assert client.request("DELETE", f"/api/chunks/{b2}", json={}, headers=admin).status_code == 202
        world.post("/api/queue/placement", {"chunk_id": w2, "placement": {"kind": "front"}}, status=200)

    frames = world.stream(during, params={"from": "latest"})

    assert [f["event"] for f in frames] == ["queue-changed", "queue-changed"]
    swaps = [touches for kind, touches in _touched(world, since=joined) if kind == HubEventType.QUEUE_CHANGED]
    assert swaps == [
        frozenset({world.blizzard}),
        frozenset({world.winter}),
        *[frozenset({world.blizzard})] * 4,
        frozenset({world.winter}),
    ]


def test_a_deleted_chunks_frames_reach_the_viewers_of_the_project_it_was_in(world: World) -> None:
    gone = world.chunk("w:1", world.winter)

    def during() -> None:
        response = world.hub.client.request("DELETE", f"/api/chunks/{gone}", json={}, headers=world.admin)
        assert response.status_code == 202, response.text

    frames = world.stream(during, params={"from": "latest"})

    assert [f["event"] for f in frames] == ["chunk-changed", "queue-changed"]
    assert json.loads(frames[0]["data"])["cause"] == "deleted"


def _urgencies(world: World, *slugs: str) -> None:
    """Create each urgency, least urgent last, after the tenant's own ``standard``."""
    for slug in slugs:
        response = world.hub.client.post("/api/urgencies", json={"name": slug, "slug": slug}, headers=world.admin)
        assert response.status_code == 201, response.text


def _position(world: World, urgency: str, after: str | None) -> httpx2.Response:
    body = {"urgency": urgency, "after": after}
    return world.hub.client.post("/api/urgencies/order/position", json=body, headers=world.admin)


def _put_order(world: World, *slugs: str) -> httpx2.Response:
    return world.hub.client.put("/api/urgencies/order", json={"urgencies": slugs}, headers=world.admin)


def _apply_order(world: World, *slugs: str) -> httpx2.Response:
    document = {"version": 3, "urgency_order": slugs}
    return world.hub.client.post("/api/config/apply", json=document, headers=world.admin)


@pytest.mark.parametrize(
    ("reorder", "args"),
    [
        (_position, ("cold", None)),
        (_put_order, ("cold", "standard", "hot", "unused")),
        (_apply_order, ("cold", "standard", "hot", "unused")),
    ],
)
def test_an_urgency_reorder_is_silent_to_a_viewer_whose_chunks_it_passed(
    world: World, reorder: Callable[..., httpx2.Response], args: tuple[str | None, ...]
) -> None:
    _urgencies(world, "hot", "cold", "unused")
    world.chunk("w:1", world.winter)
    for token, urgency in (("b:1", "hot"), ("b:2", "cold"), ("b:3", "cold")):
        world.chunk(token, world.blizzard, urgency=urgency)
    joined = world.events.latest_id()

    def during() -> None:
        response = reorder(world, *args)
        assert response.status_code == 200, response.text

    assert world.stream(during, params={"from": "latest"}) == []
    assert (HubEventType.QUEUE_CHANGED, frozenset({world.blizzard})) in _touched(world, since=joined)


def test_an_urgency_reorder_names_the_projects_of_the_chunks_it_moved(world: World) -> None:
    _urgencies(world, "hot", "unused")
    world.chunk("w:1", world.winter)
    world.chunk("b:1", world.blizzard, urgency="hot")
    world.chunk("w:2", world.winter, ready=False, urgency="hot")
    before = world.events.latest_id()

    for urgency, after in (("unused", None), ("standard", "hot"), ("hot", "standard")):
        assert _position(world, urgency, after).status_code == 200

    assert _touched(world, since=before) == [
        (HubEventType.QUEUE_CHANGED, TENANT_ONLY),
        (HubEventType.QUEUE_CHANGED, frozenset({world.winter})),
        (HubEventType.QUEUE_CHANGED, frozenset({world.blizzard})),
    ], "an urgency no ready chunk has moves none; else the moved urgency's ready chunks' project is named"


def test_completing_a_prerequisite_publishes_each_dependent_under_its_own_project(world: World) -> None:
    first = world.chunk("b:1", world.blizzard)
    waiting = [world.chunk("w:1", world.winter), world.chunk("b:2", world.blizzard)]
    world.chunk("w:2", world.winter)
    for dependent in waiting:
        world.post(f"/api/chunks/{dependent}/dependencies", {"prerequisite_chunk_id": first})
    before = world.events.latest_id()

    world.post(f"/api/chunks/{first}/pause")
    assert len([e for e in world.events.replay_since(before) if e.type == HubEventType.CHUNK_CHANGED]) == 1
    before = world.events.latest_id()
    world.post(f"/api/chunks/{first}/complete")
    world.post(f"/api/chunks/{first}/complete")

    changed = [e for e in world.events.replay_since(before) if e.type == HubEventType.CHUNK_CHANGED]
    named = [(json.loads(e.data)["chunk_id"], e.touches) for e in changed]
    completed = (first, frozenset({world.blizzard}))
    assert [named[0], *named[3:]] == [completed, completed], "a repeated completion meets nothing"
    assert set(named[1:3]) == {(waiting[0], frozenset({world.winter})), (waiting[1], frozenset({world.blizzard}))}
    assert "cause" not in json.loads(changed[1].data)


@pytest.mark.parametrize("sent", ["0", "1", "3", "999999", "-1"])
@pytest.mark.parametrize("carrier", ["header", "query"])
def test_any_number_a_narrowed_subscriber_sends_gets_the_whole_replay(world: World, sent: str, carrier: str) -> None:
    for status in ("ready", "running", "done"):
        world.events.publish_chunk_changed("ch_b", status, project_id=world.blizzard)
        world.events.publish_chunk_changed("ch_w", status, project_id=world.winter)

    frames = (
        world.stream(headers={"Last-Event-ID": sent})
        if carrier == "header"
        else world.stream(params={"last_event_id": sent})
    )

    assert [json.loads(f["data"])["status"] for f in frames] == ["ready", "running", "done"]


@pytest.mark.parametrize("sent", ["0", "1", "2", "999999"])
def test_from_latest_reads_a_narrowed_subscribers_number_as_no_resume_point(world: World, sent: str) -> None:
    for status in ("ready", "running"):
        world.events.publish_chunk_changed("ch_w", status, project_id=world.winter)

    assert world.stream(headers={"Last-Event-ID": sent}, params={"from": "latest"}) == []


def test_a_cursor_resumes_a_narrowed_and_a_tenant_wide_stream_after_its_event(world: World) -> None:
    ids = [world.events.publish_chunk_changed("ch_w", s, project_id=world.winter) for s in ("ready", "running", "done")]
    cursor = world.events.snapshot()[0].cursor

    narrowed = world.stream(headers={"Last-Event-ID": cursor})
    assert [json.loads(f["data"])["status"] for f in narrowed] == ["running", "done"]

    wide = world.hub.client.get("/api/events/stream", headers=world.admin | {"Last-Event-ID": cursor})
    assert [f["id"] for f in parse_sse_frames(wide.text)] == [str(i) for i in ids[1:]]


def test_a_named_project_filters_on_top_of_the_viewers_reach(world: World) -> None:
    both = seed_member_with(
        world.hub,
        "both",
        {p: builtin_role(world.hub, Role.GUEST) for p in (world.blizzard, world.winter)},
    )
    for project in (world.blizzard, world.winter):
        world.events.publish_queue_changed([project])
        world.events.publish_chunk_changed(f"ch_{project}", "ready", project_id=project)

    frames = world.stream(headers=both, params={"project": world.winter})

    assert [f["event"] for f in frames] == ["queue-changed", "chunk-changed"]
    assert json.loads(frames[1]["data"])["chunk_id"] == f"ch_{world.winter}"


def _while_registering(world: World, monkeypatch: pytest.MonkeyPatch, commit: Callable[[], object]) -> None:
    """Run ``commit`` once a stream has passed its gate and before its broker registers it."""
    broker, subscribe = world.events, world.events.subscribe

    def committed_first(owner: str | None = None, session: str | None = None, *, identity: str | None = None) -> Any:
        commit()
        return subscribe(owner, session, identity=identity)

    monkeypatch.setattr(broker, "subscribe", committed_first)


def test_a_grant_changed_while_a_stream_opens_narrows_that_stream(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = seed_user(world.hub, username="grace", role=Role.GUEST)
    tenant, guest = default_tenant(world.hub.engine), builtin_role(world.hub, Role.GUEST)

    def commit() -> None:
        seed_grant(world.hub.engine, tenant, user.user_id, world.winter, guest)
        seed_grant(world.hub.engine, tenant, user.user_id, None, None)

    _publish_one_of_each_kind(world.events, world.blizzard)
    world.events.publish_queue_changed([world.winter])
    _while_registering(world, monkeypatch, commit)

    headers = {"Authorization": f"Bearer {seed_session(world.hub, user)}"}
    frames = world.stream(headers=headers)

    assert [f["event"] for f in frames] == ["queue-changed"]
    assert len(frames[0]["id"]) == 32


@pytest.mark.parametrize("ending", ["membership", "session"])
def test_a_membership_or_session_ended_while_a_stream_opens_ends_that_stream(
    world: World, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    user = seed_user(world.hub, username="grace", role=Role.GUEST)
    actor = seed_user(world.hub, username="ada", role=Role.ADMIN)
    token = seed_session(world.hub, user)

    def commit() -> None:
        if ending == "membership":
            members = world.hub.resolve_hub(TenantMembers)
            subject = members.member(user, tenant=default_tenant(world.hub.engine))
            members.change(actor=_acting(actor.user_id), subject=subject, to_role=None)
        else:
            session = world.hub.resolve_hub(IReadSessionRepository).get_by_hash(SessionId(token).hash)
            assert session is not None
            world.hub.resolve_hub(AuthService).revoke(session)

    world.events.publish_queue_changed([world.winter])
    _while_registering(world, monkeypatch, commit)

    response = world.hub.client.get("/api/events/stream", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200
    assert parse_sse_frames(response.text) == []
    assert world.events.subscriber_count() == 0


def _acting(user_id: str) -> ResolvedIdentity:
    return ResolvedIdentity(
        user_id=user_id,
        username=user_id,
        display_name=user_id,
        tenant=None,
        role=Role.ADMIN,
        permissions=frozenset(),
        hub_admin=False,
        reach=EVERY_VERB,
    )
