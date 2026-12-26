"""The chunk, queue and flow views of two projects landing on one branch (component tier): a member of ``winter`` alone
reads its queue, backlog and line numbered from one, learns of ``blizzard``'s chunks only that one is waited on, and is
told nowhere where the work runs; a guest of the whole tenant reads it all."""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from tests.support.flow_driver_world import World
from tests.support.hub_node_artifacts import record_landing
from tests.support.reach_seeds import builtin_role, seed_member_with, seed_role
from tests.support.scaffolding import (
    chunk_stores,
    chunk_unit,
    count_queries,
    default_project,
    flow_unit,
    hub_store_connections,
    ingest,
    link_project,
    report_escalation,
    report_question,
    seed_project,
    seed_runner,
    seed_session,
    seed_user,
    stamp,
)
from winter_fleet.auth_core import Permission, Role
from winter_fleet.foundation.escalation_causes import EscalationCause
from winter_fleet.hub.config import AUTH_MODE_OAUTH
from winter_fleet.hub.domain.actions.effects import Pass
from winter_fleet.hub.domain.chunk.model import (
    CloseEnqueueDecision,
    DecisionChoice,
    WorkItemCloseOutcome,
    WorkRef,
    decide_close_enqueue,
)
from winter_fleet.hub.domain.chunk.ports.fence import EpochAdmission
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal.flow_store import FlowStore
from winter_fleet.wire.chunk import ChunkDetail, ChunksPageView
from winter_fleet.wire.queue import BacklogPageView, QueuePageView

_RUNNER_NAME = "borealis-builder"
_CURSOR = ("next_cursor", "cursor")
_SCRATCH = "/home/borealis/scratch is not writable"


class _Shared:
    """Two projects whose chunks land on one repository's branch, with a caller who sees one and one who sees both."""

    def __init__(self, tmp_path: Path) -> None:
        self.world = World(tmp_path, auth_mode=AUTH_MODE_OAUTH)
        self.hub = hub = self.world.hub
        hub.client.cookies.set("bz_session", seed_session(hub, seed_user(hub, username="root", role=Role.SUPERUSER)))
        self.winter = default_project(hub.engine)
        self.blizzard = str(seed_project(hub.engine, "blizzard"))
        [repository] = self.admin("/api/repositories")["repositories"]
        link_project(hub.engine, project=self.blizzard, source="default", repository=repository["slug"])
        seed_runner(hub, "r1", name=_RUNNER_NAME, projects=(self.winter, self.blizzard))
        guest = builtin_role(hub, Role.GUEST)
        self.member = seed_member_with(hub, "visitor", {self.winter: guest})
        self.guest = seed_member_with(hub, "everywhere", {None: guest})
        self.reader = TestClient(hub.wired_app)
        self.refs = iter(range(1, 100))

    def admin(self, path: str) -> Any:
        return _ok(self.hub.client.get(path))

    def get(self, path: str, headers: dict[str, str], **params: Any) -> Any:
        """``path`` as the caller ``headers`` sign in reads it."""
        return _ok(self.reader.get(f"/api/{path}", headers=headers, params=params))

    def post(self, path: str, body: dict[str, Any] | None = None) -> Any:
        answer = self.hub.client.post(f"/api/{path}", json=body or {})
        assert answer.is_success, answer.text
        return answer.json() if answer.content else None

    def chunk(self, project: str, *, promote: bool = True) -> str:
        self.hub.clock.advance(timedelta(seconds=1))
        pointer = {"source": "default", "ref": str(next(self.refs))}
        return ingest(self.hub, [pointer], promote=promote, project=project)

    def wait(self, dependent: str, prerequisite: str) -> None:
        self.post(f"chunks/{dependent}/dependencies", {"prerequisite_chunk_id": prerequisite})

    def in_line(self, *projects: str) -> list[str]:
        """A chunk of each of ``projects``, submitted in that order, each past its first ``pending`` turn."""
        chunks: list[str] = []
        for project in projects:
            chunks.append(self.world.at_merge(ref=str(next(self.refs)), project=project))
            self.hub.clock.advance(timedelta(seconds=1))
        self.hub.settle_turns()
        return chunks

    def flow(self, headers: dict[str, str]) -> dict[str, Any]:
        [flow] = self.get("flows", headers)["flows"]
        assert flow == self.get(f"flows/{flow['flow_id']}", headers)
        return flow


def _ok(response: Any) -> Any:
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def shared(tmp_path: Path) -> _Shared:
    return _Shared(tmp_path)


def _pages(
    shared: _Shared, path: str, headers: dict[str, str], rows: str = "entries", *, by: tuple[str, str] = _CURSOR
) -> list[dict[str, Any]]:
    """Every page of ``path`` read to its end, one row each, following ``by``: a page's field, and the parameter that
    takes it."""
    pages: list[dict[str, Any]] = []
    cursor: dict[str, Any] = {}
    while True:
        page = shared.get(path, headers, limit=1, **cursor)
        assert len(page[rows]) == 1
        pages.append(page)
        if page[by[0]] is None:
            return pages
        cursor = {by[1]: page[by[0]]}


@pytest.mark.parametrize("path", ["queue", "backlog"])
def test_a_member_reads_its_list_numbered_without_gaps_to_the_end(shared: _Shared, path: str) -> None:
    order = [shared.blizzard, shared.winter, shared.blizzard, shared.blizzard, shared.winter, shared.winter]
    chunks = [(project, shared.chunk(project, promote=path == "queue")) for project in order]
    seen = [chunk for project, chunk in chunks if project == shared.winter]
    hidden = {chunk for project, chunk in chunks if project == shared.blizzard}

    whole = shared.get(path, shared.member)
    pages = _pages(shared, path, shared.member)

    first = whole["entries"][0]["position"]
    assert [(e["chunk_id"], e["position"] - first) for e in whole["entries"]] == list(zip(seen, range(3), strict=True))
    assert [page["entries"][0] for page in pages] == whole["entries"]
    assert [page["next_cursor"] for page in pages] == [*seen[:-1], None]
    assert not [each for each in hidden if each in str(whole) + str(pages)]
    assert shared.get(path, shared.member, project=shared.winter) == whole
    everything = shared.get(path, shared.guest)["entries"]
    assert [(e["chunk_id"], e["position"] - first) for e in everything] == [
        (chunk, at) for at, (_, chunk) in enumerate(chunks)
    ]


@pytest.mark.parametrize("path", ["chunks", "queue", "backlog"])
def test_a_members_listing_costs_the_same_however_many_chunks(shared: _Shared, path: str) -> None:
    def add(count: int) -> None:
        for _ in range(count):
            hidden, own = (
                shared.chunk(project, promote=path != "backlog") for project in (shared.blizzard, shared.winter)
            )
            shared.wait(own, hidden)

    add(2)
    before = count_queries(shared.hub.engine, lambda: shared.get(path, shared.member))
    add(6)

    assert count_queries(shared.hub.engine, lambda: shared.get(path, shared.member)) == before


def _marks(shared: _Shared, chunk: str, headers: dict[str, str]) -> dict[str, tuple[Any, bool]]:
    """``chunk``'s blocked marking and whether it is blocked elsewhere, on each view that gives them."""
    listed = {row["chunk_id"]: row for row in shared.get("chunks", headers)["chunks"]}
    queued = {row["chunk_id"]: row for row in shared.get("queue", headers)["entries"]}
    rows = {"list": listed[chunk], "queue": queued[chunk], "detail": shared.get(f"chunks/{chunk}", headers)}
    return {view: (row["blocked"], row["blocked_elsewhere"]) for view, row in rows.items()}


def test_a_wait_on_a_hidden_chunk_shows_only_as_blocked_elsewhere(shared: _Shared) -> None:
    hidden, behind = shared.chunk(shared.blizzard), shared.chunk(shared.blizzard)
    ahead, waiting = shared.chunk(shared.winter), shared.chunk(shared.winter)
    shared.wait(waiting, hidden)
    shared.wait(behind, waiting)

    assert set(_marks(shared, waiting, shared.member).values()) == {(None, True)}
    detail = shared.get(f"chunks/{waiting}", shared.member)
    assert detail["neighborhood"] == {"prerequisites": [], "dependents": []}
    # Its one dependent is hidden, and still refuses the delete.
    assert detail["delete_refusal"] == shared.get(f"chunks/{waiting}", shared.guest)["delete_refusal"] == "dependents"
    answers = [detail, *(shared.get(path, shared.member) for path in ("chunks", "queue"))]
    assert not [each for each in (hidden, behind) if each in str(answers)]
    blocked = {"prerequisite_chunk_id": hidden, "unmet_count": 1}
    assert list(_marks(shared, waiting, shared.guest).values()) == [(blocked, False)] * 3
    around = shared.get(f"chunks/{waiting}", shared.guest)["neighborhood"]
    assert [len(around[side]) for side in ("prerequisites", "dependents")] == [1, 1]

    # One of its own beside it is named and counted alone.
    shared.wait(waiting, ahead)
    blocked = {"prerequisite_chunk_id": ahead, "unmet_count": 1}
    assert list(_marks(shared, waiting, shared.member).values()) == [(blocked, True)] * 3

    shared.post(f"chunks/{hidden}/complete")
    assert list(_marks(shared, waiting, shared.member).values()) == [(blocked, False)] * 3


def test_a_submission_behind_a_hidden_one_is_never_shown_as_next(shared: _Shared) -> None:
    hidden, behind = shared.in_line(shared.blizzard, shared.winter)
    shared.world.poll_due()

    def places(headers: dict[str, str]) -> list[tuple[str, str, int, int]]:
        return [(p["chunk_id"], p["state"], p["position"], p["arrival"]) for p in shared.flow(headers)["line"]]

    assert [each[:3] for each in places(shared.guest)] == [(hidden, "next", 1), (behind, "waiting", 2)]
    assert places(shared.member) == [(behind, "waiting", 1, 1)]
    listed = {row["chunk_id"]: row for row in shared.get("chunks", shared.member)["chunks"]}
    for row in (listed[behind], shared.get(f"chunks/{behind}", shared.member)):
        assert [(p["state"], p["position"]) for p in row["flow_places"]] == [("waiting", 1)]
    [submission] = shared.get(f"chunks/{behind}/flow-submissions", shared.member)["items"]
    assert submission["arrival"] == 1

    shared.world.action.answer = Pass(choice="landed")
    shared.world.tick()
    assert shared.get(f"chunks/{hidden}", shared.guest)["status"] == "done"
    shared.world.action.answer = Pass(choice="pending")
    shared.world.poll_due()
    assert places(shared.member) == [(behind, "next", 1, 1)]


def test_a_flow_tells_a_member_nothing_of_a_hidden_chunks_turns(shared: _Shared) -> None:
    hidden, own = shared.in_line(shared.blizzard, shared.winter)
    shared.world.poll_due()
    [submission] = shared.world.submissions(hidden)
    connections = hub_store_connections(shared.hub.engine)
    flows = FlowStore(connections, shared.hub.clock)
    with flow_unit(connections, submission) as unit:
        flows.take_turn(submission.submission_id, terms=(), at=shared.hub.clock.now(), transaction=unit)
    assert shared.flow(shared.guest)["turn"]["chunk_id"] == hidden
    assert shared.flow(shared.member)["turn"] is None
    with shared.hub.engine.begin() as conn:
        landed = {"flow_id": submission.flows[0].flow_id, "submission_id": submission.submission_id}
        landed |= {"chunk_id": hidden, "kind": "landed", "revision": "sha", "at": shared.hub.clock.now()}
        conn.execute(sa.insert(s.flow_facts).values(stamp(s.flow_facts, **landed)))

    flow, whole = shared.flow(shared.member), shared.flow(shared.guest)

    assert whole["last_landing"]["chunk_id"] == hidden
    assert (flow["turn"], flow["last_verdict"], flow["last_landing"]) == (None, None, None)
    pages = _pages(shared, f"flows/{flow['flow_id']}/record", shared.member, "facts", by=("next_before", "before"))
    record = [page["facts"][0] for page in pages]
    assert {fact["chunk_id"] for fact in record} == {own}
    assert [fact["id"] for fact in record] == list(range(len(record), 0, -1))
    assert hidden not in str(flow) + str(pages)


def test_a_flow_fact_has_one_id_wherever_a_member_reads_it(shared: _Shared) -> None:
    _, *own = shared.in_line(shared.blizzard, shared.winter, shared.winter)
    shared.world.poll_due()
    shared.world.action.answer = Pass(choice="landed")
    while any(shared.get(f"chunks/{chunk}", shared.guest)["status"] != "done" for chunk in own):
        shared.world.tick()
    [submission] = shared.world.submissions(own[0])
    with shared.hub.engine.begin() as conn:
        landed = {"flow_id": submission.flows[0].flow_id, "submission_id": submission.submission_id}
        landed |= {"chunk_id": own[0], "kind": "landed", "revision": "sha", "at": shared.hub.clock.now()}
        conn.execute(sa.insert(s.flow_facts).values(stamp(s.flow_facts, **landed)))

    flow = shared.flow(shared.member)
    record = shared.get(f"flows/{flow['flow_id']}/record", shared.member)["facts"]

    assert [fact["id"] for fact in record] == list(range(len(record), 0, -1))
    for chunk in own:
        detail = shared.get(f"chunks/{chunk}", shared.member)["flow_record"]
        assert detail == [fact for fact in reversed(record) if fact["chunk_id"] == chunk]
    assert flow["last_landing"] == next(fact for fact in record if fact["kind"] == "landed")
    assert flow["last_verdict"] == next(fact for fact in record if fact["verdict"] is not None)


def test_a_member_pages_a_chunks_landings_and_close_evidence_numbered_from_one(shared: _Shared) -> None:
    pointers = {project: [str(next(shared.refs)) for _ in "ab"] for project in (shared.blizzard, shared.winter)}
    refs = {
        ingest(shared.hub, [{"source": "default", "ref": ref} for ref in named], project=project): [
            WorkRef(source="default", ref=ref) for ref in named
        ]
        for project, named in pointers.items()
    }
    _, own = refs
    stores = chunk_stores(shared.hub.engine, shared.hub.clock)
    at = shared.hub.clock.now()
    # The hidden chunk's rows come first, so none of the other's own sequences is its place.
    for chunk, closable in refs.items():
        closing = CloseEnqueueDecision(closable=frozenset(closable), skipped=frozenset())
        for repo in ("a", "b"):
            with chunk_unit(hub_store_connections(shared.hub.engine), chunk) as unit:
                record_landing(
                    stores.artifacts,
                    chunk,
                    repo=repo,
                    commit_hash=repo,
                    at=at,
                    close_decision=closing,
                    repository_id=f"rp_{repo}",
                    transaction=unit,
                )
        for intent in [each for each in stores.delivery.pending_close_intents() if each.chunk_id == chunk]:
            for _ in range(2):
                stores.delivery.record_close_attempt_deferred(intent.intent_id, at=at, resume_at=at)
        for ref in closable:
            stores.delivery.record_work_item_closure(
                chunk, pointer=ref, outcome=WorkItemCloseOutcome.FAILED, reason="no", at=at
            )

    landings = _pages(shared, f"chunks/{own}/landing-facts", shared.member, "items")
    assert [(row["sequence"], row["repo"]) for page in landings for row in page["items"]] == [(1, "a"), (2, "b")]
    path = f"chunks/{own}/close-diagnostic"
    whole = shared.get(path, shared.guest)
    for kind, cursor in (("intents", "intent_cursor"), ("closures", "closure_cursor")):
        pages = [shared.get(path, shared.member, limit=1, **{cursor: after}) for after in (0, 1)]
        assert [page[f"next_{cursor}"] for page in pages] == [1, None]
        rows = [page[kind][0] for page in pages]
        assert [row["sequence"] for row in rows] == [1, 2]
        assert [{**row, "sequence": 0} for row in rows] == [{**row, "sequence": 0} for row in whole[kind]]
        assert whole[kind][0]["sequence"] > 1
    for intent in (1, 2):
        attempts = [
            shared.get(path, shared.member, limit=1, attempt_intent_id=intent, attempt_cursor=after)["attempts"][0]
            for after in (0, 1)
        ]
        assert [(row["sequence"], row["intent_id"]) for row in attempts] == [(1, intent), (2, intent)]
    assert shared.get(path, shared.member, attempt_intent_id=3)["attempts"] == []


def _run(shared: _Shared) -> str:
    """A ``winter`` chunk that has every fact naming its runner or the runner's host; its id."""
    chunk, node = shared.world.mint(ref=str(next(shared.refs)), project=shared.winter)
    hub = shared.hub
    usage = {"chunk_id": chunk, "node_id": node, "epoch": 1, "kind": "spawn", "model": "m", "cost_usd": 0.25}
    usage |= dict.fromkeys(("input_tokens", "output_tokens", "cache_read_tokens", "cache_create_tokens"), 1)
    noted = {"chunk_id": chunk, "note": "again", "at": hub.clock.now().isoformat()}
    facts = [
        {"seq": seq, "kind": kind, "payload": payload}
        for seq, kind, payload in ((2, "usage.recorded", usage), (3, "requeue.noted", noted))
    ]
    _ok(hub.client.post("/api/fleet/events", json={"runner_id": "r1", "facts": facts}))
    report_question(hub, chunk, epoch=1, seq=4)
    with chunk_unit(hub_store_connections(hub.engine), chunk) as unit:
        chunk_stores(hub.engine, hub.clock).decisions.record_decision(
            decision_id="dec_1",
            chunk_id=chunk,
            node_id=node,
            node_name="build",
            epoch=1,
            admission=EpochAdmission.AT_OR_ABOVE,
            terminal=False,
            choices=[DecisionChoice(name="pass", description="")],
            at=hub.clock.now(),
            artifacts=[],
            imposed_by_runner_id="r1",
            close_decision=decide_close_enqueue([], lambda _: True),
            transaction=unit,
        )
    cause = EscalationCause.SCRATCH_DIRECTORY_REFUSED
    wrapped = f"cd /home/borealis/w1 && winter run {chunk}"
    report_escalation(hub, chunk, epoch=1, seq=5, cause=str(cause), detail=_SCRATCH, wrapped_takeover_command=wrapped)
    return chunk


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        yield from (found for each in cast("dict[str, Any]", value).values() for found in _strings(each))
    elif isinstance(value, list):
        yield from (found for each in cast("list[Any]", value) for found in _strings(each))


def test_no_view_tells_a_member_where_its_chunk_runs(shared: _Shared) -> None:
    chunk = _run(shared)
    told = re.compile(r"\br1\b|\bw1\b|\benv-\w+|\benv\b|borealis")
    paths = ["chunks", f"chunks/{chunk}", "questions", "decisions"]

    def telling(headers: dict[str, str]) -> dict[str, list[str]]:
        return {path: [each for each in _strings(shared.get(path, headers)) if told.search(each)] for path in paths}

    assert all(telling(shared.guest).values())
    assert telling(shared.member) == {path: [] for path in paths}
    detail = shared.get(f"chunks/{chunk}", shared.member)
    assert (detail["route"], detail["escalation"]["detail"]) == (None, None)
    assert [len(detail[each]) for each in ("usage", "questions", "runner_requeues")] == [1, 1, 1]


def test_a_control_verb_answers_a_member_without_the_runner(shared: _Shared) -> None:
    chunk = _run(shared)
    role = seed_role(shared.hub, [Permission.FLEET_VIEW, Permission.CHUNK_CONTROL])
    headers = seed_member_with(shared.hub, "operator", {shared.winter: role})

    paused = shared.reader.post(f"/api/chunks/{chunk}/pause", json={}, headers=headers)

    assert paused.status_code == 202, paused.text
    assert [paused.json()[key] for key in ("runner_id", "runner_name", "workspace_id")] == [None] * 3


@pytest.mark.parametrize(("views_all", "position"), [(True, 2), (False, 1)])
def test_a_control_verb_places_a_chunk_as_its_callers_own_read_does(
    shared: _Shared, views_all: bool, position: int
) -> None:
    hidden, behind = shared.in_line(shared.blizzard, shared.winter)
    shared.world.poll_due()
    grants: dict[str | None, str] = {shared.winter: builtin_role(shared.hub, Role.CONTRIBUTOR)}
    if views_all:
        grants[None] = builtin_role(shared.hub, Role.GUEST)
    headers = seed_member_with(shared.hub, "operator", grants)

    detached = shared.reader.post(f"/api/chunks/{behind}/detach", headers=headers)

    assert detached.status_code == 202, detached.text
    assert hidden not in detached.text
    for answer in (detached.json(), shared.get(f"chunks/{behind}", headers)):
        assert [(place["state"], place["position"]) for place in answer["flow_places"]] == [("waiting", position)]


def test_a_client_reads_a_chunk_from_a_hub_that_never_says_blocked_elsewhere(shared: _Shared) -> None:
    chunk, _ = shared.chunk(shared.winter), shared.chunk(shared.winter, promote=False)
    answers = [
        (ChunkDetail, f"chunks/{chunk}"),
        (ChunksPageView, "chunks"),
        (QueuePageView, "queue"),
        (BacklogPageView, "backlog"),
    ]
    for model, path in answers:
        body = shared.get(path, shared.guest)
        rows = body.get("chunks") or body.get("entries") or [body]
        for row in rows:
            assert row.pop("blocked_elsewhere") is False

        read = model.model_validate(body)

        assert "'blocked_elsewhere': True" not in str(read.model_dump())
