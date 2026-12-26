"""The flow routes and the chunk reads' places (component tier), over a wired hub whose ``merge`` node lands with an
action holding each visit ``pending``: every place the routes and the chunk reads answer is the one the line judges,
``active`` keeps exactly the flows a board shows, and the record pages newest first to its end."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from tests.support.flow_driver_world import (
    _GRAPH,  # pyright: ignore[reportPrivateUsage]  # shared test helper, imported from tests.support.flow_driver_world
    World,
)
from tests.support.flow_route_lines import Line
from tests.support.hub_node_artifacts import record_landing
from tests.support.scaffolding import (
    chunk_stores,
    chunk_unit,
    count_rows_read,
    flow_unit,
    hub_scoped,
    hub_store_connections,
    report_lease,
    seed_runner,
    stamp,
)
from winter_fleet.foundation.escalation_causes import EscalationCause
from winter_fleet.hub.api.board_window import BOARD_DONE_WINDOW
from winter_fleet.hub.domain.actions.effects import ActionEscalation, Pass
from winter_fleet.hub.domain.chunk.model import CloseEnqueueDecision, WorkRef
from winter_fleet.hub.domain.chunk.no_code import no_code_marker
from winter_fleet.hub.domain.delivery.flows import FlowOverview, Submission, SubmissionRecord
from winter_fleet.hub.domain.kernel.transactions import ReadTransaction
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal.flow_store import FlowStore


@pytest.fixture
def line(tmp_path: Path) -> Line:
    return Line(tmp_path)


def test_chunk_landing_fact_pages(line: Line) -> None:
    artifacts = chunk_stores(line.world.hub.engine, line.world.hub.clock).artifacts
    for repo in ("z", "a"):
        with chunk_unit(hub_store_connections(line.world.hub.engine), line.first) as unit:
            record_landing(
                artifacts,
                line.first,
                repo=repo,
                commit_hash=repo,
                at=line.world.hub.clock.now(),
                close_decision=CloseEnqueueDecision(
                    closable=frozenset({WorkRef(source="default", ref="1")}), skipped=frozenset()
                ),
                transaction=unit,
            )
    url = f"/api/chunks/{line.first}/landing-facts"
    first = line.client.get(url, params={"limit": 1}).json()
    second = line.client.get(url, params={"limit": 1, "cursor": first["next_cursor"]}).json()
    assert [first["items"][0]["repo"], second["items"][0]["repo"]] == ["z", "a"]
    assert second["next_cursor"] is None
    assert line.client.get("/api/chunks/ch_missing/landing-facts").status_code == 404
    assert line.client.get(url, params={"limit": 0}).status_code == 422


def test_each_place_on_the_flow_and_on_the_chunk_reads_is_the_lines(line: Line) -> None:
    view = line.client.get(f"/api/flows/{line.flow_id}").json()
    assert [(p["state"], p["next_poll_at"] is not None) for p in view["line"]] == [
        ("polling", True),
        ("polling", True),
    ]

    line.world.poll_due()

    assert line.line() == [(line.first, "next", 1), (line.second, "waiting", 2)]
    assert line.chunk_places(line.first) == [(line.flow_id, "next", 1)]
    assert line.chunk_places(line.second) == [(line.flow_id, "waiting", 2)]


def test_a_turn_open_on_the_flow_is_landing_and_the_one_behind_it_next(line: Line) -> None:
    line.world.poll_due()
    line.take_turn(line.first)

    view = line.client.get(f"/api/flows/{line.flow_id}").json()

    assert view["turn"]["chunk_id"] == line.first
    assert line.line() == [(line.first, "landing", 1), (line.second, "next", 1)]
    assert line.chunk_places(line.first) == [(line.flow_id, "landing", 1)]


def test_a_chunk_a_person_holds_is_passed_over_and_the_one_behind_it_next(line: Line) -> None:
    line.world.poll_due()
    line.world.action.answer = Pass(
        choice=None, escalation=ActionEscalation(EscalationCause.FORGE_AUTH, "token revoked")
    )
    line.world.tick()
    assert line.world.detail(line.first)["status"] == "needs_human"

    assert line.line() == [(line.first, "passed-over", 1), (line.second, "next", 1)]
    assert line.chunk_places(line.first) == [(line.flow_id, "passed-over", 1)]

    assert line.client.post(f"/api/chunks/{line.first}/pause", json={}).status_code == 202
    line.world.hub.clock.advance(timedelta(seconds=1))
    assert line.client.post(f"/api/chunks/{line.first}/requeues").status_code == 202
    assert line.world.detail(line.first)["status"] == "paused"

    assert line.chunk_places(line.first) == [(line.flow_id, "passed-over", 1)]


def test_a_chunks_detail_carries_every_fact_its_submissions_wrote(line: Line) -> None:
    record = line.world.detail(line.first)["flow_record"]

    assert [(f["flow_id"], f["kind"], f["outcome"]) for f in record] == [
        (line.flow_id, "submitted", None),
        (line.flow_id, "turn-started", None),
        (line.flow_id, "turn-ended", "pending"),
    ]
    assert [f["id"] for f in record] == sorted(f["id"] for f in record)


def test_active_keeps_exactly_the_flows_in_line_or_moved_within_the_board_window(line: Line) -> None:
    def active() -> list[str]:
        return [flow["flow_id"] for flow in line.client.get("/api/flows", params={"active": True}).json()["flows"]]

    assert active() == [line.flow_id]
    for chunk_id in (line.first, line.second):
        assert line.client.post(f"/api/chunks/{chunk_id}/stop", json={}).status_code == 202
    view = line.client.get(f"/api/flows/{line.flow_id}").json()
    assert view["line"] == []
    assert active() == [line.flow_id]

    line.world.hub.clock.advance(BOARD_DONE_WINDOW - timedelta(seconds=1))
    assert active() == [line.flow_id]
    line.world.hub.clock.advance(timedelta(seconds=2))

    assert active() == []
    assert [flow["flow_id"] for flow in line.client.get("/api/flows").json()["flows"]] == [line.flow_id]


def test_list_dispatches_to_active_or_full_overviews(line: Line, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    active_overviews = FlowStore.active_flow_overviews
    all_overviews = FlowStore.flow_overviews

    def active(self: FlowStore, *, since: datetime) -> list[FlowOverview]:
        calls.append("active")
        assert since == line.world.hub.clock.now() - BOARD_DONE_WINDOW
        return active_overviews(self, since=since)

    def all_flows(self: FlowStore) -> list[FlowOverview]:
        calls.append("all")
        return all_overviews(self)

    monkeypatch.setattr(FlowStore, "active_flow_overviews", active)
    monkeypatch.setattr(FlowStore, "flow_overviews", all_flows)
    assert [f["flow_id"] for f in line.client.get("/api/flows", params={"active": True}).json()["flows"]] == [
        line.flow_id
    ]
    assert calls == ["active"]
    calls.clear()
    assert [f["flow_id"] for f in line.client.get("/api/flows").json()["flows"]] == [line.flow_id]
    assert calls == ["all"]


def test_a_submission_closed_between_the_chunk_reads_holds_no_place(
    line: Line, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The chunk reads find the chunks' open submissions, then read the line over their flows. A submission that
    closes in between — its chunk bounced off the node — holds no place in either read, never a failed one."""
    closing = line.submission(line.first)
    store = FlowStore(hub_store_connections(line.world.hub.engine), line.world.hub.clock)
    found_open = FlowStore.open_submissions_of

    def then_closed(
        self: FlowStore, chunk_ids: Sequence[str], *, transaction: ReadTransaction | None = None, finished: bool = False
    ) -> list[Submission]:
        found = found_open(self, chunk_ids, transaction=transaction, finished=finished)
        with flow_unit(hub_store_connections(line.world.hub.engine), closing) as unit:
            store.close(closing.submission_id, outcome="superseded", at=line.world.hub.clock.now(), transaction=unit)
        return found

    monkeypatch.setattr(FlowStore, "open_submissions_of", then_closed)

    assert line.chunk_places(line.first) == []
    assert line.chunk_places(line.second) == [(line.flow_id, "polling", 1)]


def test_a_withdrawal_is_no_verdict(line: Line) -> None:
    assert line.client.post(f"/api/chunks/{line.first}/stop", json={}).status_code == 202

    view = line.client.get(f"/api/flows/{line.flow_id}").json()

    assert view["last_verdict"] is None
    assert view["last_landing"] is None


def test_the_record_pages_newest_first_and_next_before_ends_the_walk(line: Line) -> None:
    ids: list[int] = []
    before: int | None = None
    while True:
        params = {"limit": 2, **({"before": before} if before is not None else {})}
        page = line.client.get(f"/api/flows/{line.flow_id}/record", params=params).json()
        ids.extend(fact["id"] for fact in page["facts"])
        before = page["next_before"]
        if before is None:
            break

    assert len(ids) == 6
    assert ids == sorted(ids, reverse=True)
    assert {fact["id"] for fact in line.world.detail(line.first)["flow_record"]} <= set(ids)


def test_a_runner_token_answers_403_on_every_flow_route(line: Line) -> None:
    runner = {"Authorization": f"Bearer {seed_runner(line.world.hub, 'r9')}"}

    for path in ("/api/flows", f"/api/flows/{line.flow_id}", f"/api/flows/{line.flow_id}/record"):
        assert line.client.get(path, headers=runner).status_code == 403, path


def test_another_tenants_flow_answers_404(line: Line) -> None:
    assert line.client.get("/api/flows/flw_missing").status_code == 404
    other = line.world.hub.add_tenant("other")

    assert other.client.get("/api/flows").json()["flows"] == []
    assert other.client.get(f"/api/flows/{line.flow_id}").status_code == 404
    assert other.client.get(f"/api/flows/{line.flow_id}/record").status_code == 404


def test_the_last_verdict_is_the_newest_turn_whose_outcome_closed_its_submission(line: Line) -> None:
    line.world.poll_due()
    line.world.action.answer = Pass(choice="failure")
    line.world.tick()

    verdict = line.client.get(f"/api/flows/{line.flow_id}").json()["last_verdict"]

    assert (verdict["chunk_id"], verdict["kind"], verdict["outcome"]) == (line.first, "turn-ended", "failure")
    assert line.line() == [(line.second, "next", 1)]


def test_each_turn_ended_entry_carries_its_verdict_and_a_wait_none(line: Line) -> None:
    line.world.poll_due()
    line.world.action.answer = Pass(choice="failure")
    line.world.tick()

    ended = [f for f in line.world.detail(line.first)["flow_record"] if f["kind"] == "turn-ended"]
    record = line.client.get(f"/api/flows/{line.flow_id}/record").json()["facts"]

    assert [(f["outcome"], f["verdict"], f["wait"], f["rework"]) for f in ended] == [
        ("pending", None, True, False),
        ("failure", "bounced", False, False),
    ]
    assert {(f["verdict"], f["wait"], f["rework"]) for f in record if f["kind"] != "turn-ended"} == {
        (None, False, False)
    }


def test_the_chunk_list_carries_the_latest_bounce_and_the_graph_progress(line: Line) -> None:
    line.world.poll_due()
    line.world.action.answer = Pass(choice="failure")
    line.world.tick()

    row = {r["chunk_id"]: r for r in line.client.get("/api/chunks").json()["chunks"]}[line.first]
    [bounce] = line.world.detail(line.first)["bounces"]

    assert (row["latest_bounce"], row["bounce_count"]) == (bounce, 1)
    assert (bounce["withdrawn"], bounce["rework"]) == (True, False)
    assert row["graph_name"] == line.world.detail(line.first)["graph_name"]
    assert [(n["name"], n["state"], n["executor"]) for n in row["graph_progress"]] == [
        ("build", "current", "runner"),
        ("merge", "failed", "hub"),
    ]


def test_the_chunk_list_reads_every_bounced_chunks_submissions_in_one_read(
    line: Line, monkeypatch: pytest.MonkeyPatch
) -> None:
    line.world.action.answer = Pass(choice="failure")
    line.world.poll_due()
    line.world.tick()
    line.world.poll_due()
    line.world.tick()
    batched: list[list[str]] = []
    single: list[str] = []
    batch_read = FlowStore.submissions_of_chunks

    def spy_batch(self: FlowStore, chunk_ids: Sequence[str]) -> dict[str, list[SubmissionRecord]]:
        batched.append(sorted(chunk_ids))
        return batch_read(self, chunk_ids)

    def spy_single(self: FlowStore, chunk_id: str) -> list[SubmissionRecord]:
        single.append(chunk_id)
        return []

    monkeypatch.setattr(FlowStore, "submissions_of_chunks", spy_batch)
    monkeypatch.setattr(FlowStore, "submissions_of", spy_single)

    rows = {r["chunk_id"]: r for r in line.client.get("/api/chunks").json()["chunks"]}

    assert batched == [sorted([line.first, line.second])]
    assert single == []
    assert rows[line.first]["latest_bounce"]["withdrawn"] is True
    assert rows[line.second]["latest_bounce"]["withdrawn"] is True


#: The delivery graph with a ``conflict`` choice sending ``merge`` back to ``build``, and a cap of one bounce.
_CONFLICT_GRAPH = _GRAPH.replace(
    "    action: test.held-landing\n", "    action: test.held-landing\n    bounce_cap: 1\n", 1
).replace(
    """        failure:
          description: Failed to land.
          to: build
""",
    """        failure:
          description: Failed to land.
          to: build
        conflict:
          description: Conflicts with its base.
          to: build
""",
    1,
)


def test_a_conflict_bounce_is_rework_only_while_its_turn_routes_it_back_and_not_once_past_its_cap(
    tmp_path: Path,
) -> None:
    world = World(tmp_path, extra_answers=frozenset({"conflict"}))
    world.action.answer = Pass(choice="conflict")
    chunk_id = world.at_merge(_CONFLICT_GRAPH)
    world.hub.settle_turns()

    def latest() -> dict[str, Any]:
        row = {r["chunk_id"]: r for r in world.hub.client.get("/api/chunks").json()["chunks"]}[chunk_id]
        return row["latest_bounce"]

    first = latest()
    assert (first["cause"], first["withdrawn"], first["rework"]) == ("conflict", True, True)
    [ended] = [f for f in world.detail(chunk_id)["flow_record"] if f["kind"] == "turn-ended"]
    assert (ended["outcome"], ended["verdict"], ended["rework"]) == ("conflict", "bounced", True)

    detail = world.detail(chunk_id)
    assert detail["current_node_name"] == "build"
    # The bounce's transition back to ``build`` opened epoch 3 — the merge visit's 2 plus one.
    report_lease(world.hub, chunk_id, epoch=3, seq=2)
    world.complete(chunk_id, detail["current_node_id"], epoch=3)
    world.hub.settle_turns()

    second = latest()
    assert world.detail(chunk_id)["status"] == "needs_human"
    assert (second["cause"], second["withdrawn"], second["rework"]) == ("conflict", False, False)


# --- open turns bounded by the connected line ---


def _seed_submission(
    line: Line, *, chunk_id: str, node: str, flow_ids: Sequence[str], turning: bool, turn_id: str, ago: int = 0
) -> str:
    """A bare open submission of ``chunk_id`` on ``flow_ids`` (none for an unrelated one), optionally mid-turn."""
    now = line.world.hub.clock.now() - timedelta(seconds=ago)
    submission_id = f"fsub_{node}"
    with line.world.hub.engine.begin() as conn:
        arrival = conn.execute(hub_scoped(sa.select(sa.func.max(s.flow_submissions.c.arrival)))).scalar_one() or 0
        conn.execute(
            sa.insert(s.flow_submissions).values(
                stamp(
                    s.flow_submissions,
                    submission_id=submission_id,
                    chunk_id=chunk_id,
                    node_id=node,
                    epoch=1,
                    generation=0,
                    arrival=arrival + 1,
                    submitted_at=now,
                )
            )
        )
        for flow_id in flow_ids:
            conn.execute(
                sa.insert(s.flow_submission_flows).values(
                    stamp(s.flow_submission_flows, submission_id=submission_id, flow_id=flow_id)
                )
            )
        if turning:
            conn.execute(
                sa.insert(s.hub_turns).values(
                    stamp(s.hub_turns, turn_id=turn_id, submission_id=submission_id, started_at=now)
                )
            )
    return submission_id


def _seed_flow(line: Line, name: str) -> str:
    flow_id = f"flw_{name}"
    with line.world.hub.engine.begin() as conn:
        conn.execute(
            sa.insert(s.flows).values(
                stamp(
                    s.flows,
                    flow_id=flow_id,
                    resource=f"repo:rp_{name}/main",
                    repository_id=f"rp_{name}",
                    branch="main",
                    created_at=line.world.hub.clock.now(),
                )
            )
        )
    return flow_id


def test_open_turns_on_unrelated_flows_do_not_widen_the_reads(line: Line) -> None:
    line.world.poll_due()
    engine = line.world.hub.engine
    submissions = [
        _seed_submission(line, chunk_id=line.first, node=f"unrelated{i}", flow_ids=[], turning=False, turn_id="")
        for i in range(6)
    ]

    def reads() -> tuple[int, int, Any, Any]:
        chunks = line.client.get("/api/chunks").json()
        flow = line.client.get(f"/api/flows/{line.flow_id}").json()
        return (
            count_rows_read(engine, lambda: line.client.get("/api/chunks")),
            count_rows_read(engine, lambda: line.client.get(f"/api/flows/{line.flow_id}")),
            [(c["chunk_id"], c["flow_places"]) for c in chunks["chunks"]],
            flow["line"],
        )

    small = reads()
    with engine.begin() as conn:
        for i, submission_id in enumerate(submissions):
            conn.execute(
                sa.insert(s.hub_turns).values(
                    stamp(
                        s.hub_turns,
                        turn_id=f"htn_u{i}",
                        submission_id=submission_id,
                        started_at=line.world.hub.clock.now(),
                    )
                )
            )
    assert reads() == small


def test_a_paged_chunks_place_reflects_an_off_page_chunk_ahead_of_it_that_is_turning(line: Line) -> None:
    line.world.poll_due()
    line.take_turn(line.first)

    seen: dict[str, Any] = {}
    cursor: str | None = None
    while True:
        page = line.client.get("/api/chunks", params={"limit": 1, **({"cursor": cursor} if cursor else {})}).json()
        assert len(page["chunks"]) == 1
        seen[page["chunks"][0]["chunk_id"]] = page["chunks"][0]
        cursor = page.get("next_cursor")
        if cursor is None:
            break

    assert [(p["state"], p["position"]) for p in seen[line.second]["flow_places"]] == [("next", 1)]
    assert [(p["state"], p["position"]) for p in seen[line.first]["flow_places"]] == [("landing", 1)]


def test_a_turn_on_another_flow_reached_through_a_two_flow_submission_still_shapes_the_view(line: Line) -> None:
    third = line.world.at_merge(ref="3")
    line.world.hub.settle_turns()
    line.world.poll_due()
    there = _seed_flow(line, "there")
    ahead = line.submission(third)
    with line.world.hub.engine.begin() as conn:
        # `third` moves ahead of everything, off the requested flow and onto `there`, which `second` also joins.
        conn.execute(
            hub_scoped(
                sa.delete(s.flow_submission_flows).where(s.flow_submission_flows.c.submission_id == ahead.submission_id)
            )
        )
        conn.execute(
            hub_scoped(
                sa.update(s.flow_submissions)
                .where(s.flow_submissions.c.submission_id == ahead.submission_id)
                .values(arrival=0)
            )
        )
        for submission_id in (ahead.submission_id, line.submission(line.second).submission_id):
            conn.execute(
                sa.insert(s.flow_submission_flows).values(
                    stamp(s.flow_submission_flows, submission_id=submission_id, flow_id=there)
                )
            )
    line.take_turn(line.first)

    def second_state() -> str:
        body = line.client.get(f"/api/flows/{line.flow_id}").json()
        return next(p["state"] for p in body["line"] if p["chunk_id"] == line.second)

    behind_the_other_flow = second_state()
    with line.world.hub.engine.begin() as conn:
        conn.execute(
            sa.insert(s.hub_turns).values(
                stamp(
                    s.hub_turns,
                    turn_id="htn_ahead",
                    submission_id=ahead.submission_id,
                    started_at=line.world.hub.clock.now(),
                )
            )
        )

    assert (behind_the_other_flow, second_state()) == ("waiting", "next")


def test_a_stored_cause_and_outcome_outside_the_vocabularies_are_served_raw(line: Line) -> None:
    line.world.poll_due()
    line.world.action.answer = Pass(choice="failure")
    line.world.tick()
    with line.world.hub.engine.begin() as conn:
        conn.execute(hub_scoped(sa.update(s.chunk_bounces).values(cause="checks")))
        conn.execute(
            hub_scoped(sa.update(s.flow_facts).where(s.flow_facts.c.outcome == "failure").values(outcome="checks"))
        )

    [bounce] = line.world.detail(line.first)["bounces"]
    record = line.client.get(f"/api/flows/{line.flow_id}/record").json()["facts"]

    assert bounce["cause"] == "checks"
    assert "checks" in {f["outcome"] for f in record if f["kind"] == "turn-ended"}


def _insert_artifact(
    line: Line, chunk_id: str, *, artifact_id: str, name: str, kind: str, data: str, **cols: Any
) -> None:
    with line.world.hub.engine.begin() as conn:
        seq = conn.execute(hub_scoped(sa.select(sa.func.max(s.artifacts.c.seq)))).scalar_one() or 0
        conn.execute(
            sa.insert(s.artifacts).values(
                stamp(
                    s.artifacts,
                    artifact_id=artifact_id,
                    chunk_id=chunk_id,
                    node_id="nd_build",
                    node_name="build",
                    epoch=1,
                    name=name,
                    kind=kind,
                    data=data,
                    repo=cols.get("repo"),
                    forge=cols.get("forge"),
                    produced_at=line.world.hub.clock.now(),
                    seq=seq + 1,
                )
            )
        )


def test_a_chunks_places_leave_out_flows_it_landed_on_or_resolved_as_needing_no_code_while_the_flow_shows_it(
    line: Line,
) -> None:
    landed, no_code = _seed_flow(line, "landed"), _seed_flow(line, "nocode")
    held = line.submission(line.first)
    with line.world.hub.engine.begin() as conn:
        for flow_id in (landed, no_code):
            conn.execute(
                sa.insert(s.flow_submission_flows).values(
                    stamp(s.flow_submission_flows, submission_id=held.submission_id, flow_id=flow_id)
                )
            )
        conn.execute(
            sa.insert(s.flow_facts).values(
                stamp(
                    s.flow_facts,
                    flow_id=landed,
                    submission_id=held.submission_id,
                    chunk_id=line.first,
                    kind="landed",
                    revision="sha-landed",
                    at=line.world.hub.clock.now(),
                )
            )
        )
    _insert_artifact(
        line,
        line.first,
        artifact_id="art_nocode_commit",
        name="nocode",
        kind="git_commit",
        data="feat/x:abc123",
        repo="acme/nocode",
        forge="https://forge.example/acme/nocode.git",
    )
    payload = {
        "repo": "acme/nocode",
        "record": "rp_nocode",
        "base_branch": "main",
        "branch": "feat/x",
        "commit": "abc123",
    }
    marker_name, marker_data = no_code_marker(payload)
    _insert_artifact(
        line, line.first, artifact_id="art_nocode_marker", name=marker_name, kind="asset", data=marker_data
    )

    assert [flow_id for flow_id, _, _ in line.chunk_places(line.first)] == [line.flow_id]
    landed_line = line.client.get(f"/api/flows/{landed}").json()["line"]
    assert [p["chunk_id"] for p in landed_line] == [line.first]
