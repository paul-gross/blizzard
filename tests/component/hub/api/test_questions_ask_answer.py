"""The ask/answer rendezvous at the hub (component tier) — MVP criterion 7.

Pins the hub half of the protocol: asking parks the chunk on waiting_on_human,
answering is first-write-wins CAS, the return leg derives
delivered/delivered_at, and GET /questions lists only the open ones.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from tests.support.acts import person
from tests.support.scaffolding import (
    HubHarness,
    assert_all_timestamps_utc,
    build_hub,
    emitted_events,
    hub_scoped,
    make_ready,
    pointer_token,
    report_lease,
)
from winter_fleet.foundation.hub_event_types import HubEventType
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.operations.complete import CompleteService
from winter_fleet.hub.domain.operations.stop import StopService
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal.chunk_facts_store import ChunkFactsStore
from winter_fleet.hub.store.internal.chunk_questions_store import ChunkQuestionsStore
from winter_fleet.hub.store.transactions import HubTransactions

_POINTER = {"source": "default", "ref": "7"}

_GRAPH_YAML = """
name: default-delivery
entry: build
nodes:
  build:
    executor: runner
    prompt: |
      Build the change.
    judgement:
      prompt: |
        Assess the build.
      choices:
        pass:
          description: Complete and green.
          to: deliver
    retries:
      max: 2
      exhausted: escalate
  deliver:
    executor: hub
    action: pass
    judgement:
      choices:
        success:
          description: Delivered.
          to: done
        failure:
          description: Failed to deliver.
          to: build
"""


def _claim(hub: HubHarness) -> str:
    assert hub.client.post("/api/graphs", json={"definition_yaml": _GRAPH_YAML}).status_code == 201
    chunk_id = hub.client.post("/api/chunks", json={"tokens": [pointer_token(_POINTER)]}).json()["chunk_id"]
    make_ready(hub, chunk_id)
    claim = hub.client.post(
        "/api/fleet/routes",
        json={"chunk_id": chunk_id, "runner_id": "r1", "workspace_id": "w1", "environment_ids": ["e"]},
    )
    assert claim.status_code == 201, claim.text
    return chunk_id


def _ask(hub: HubHarness, chunk_id: str, *, question_id: str = "qn_1", question: str = "Which API?") -> None:
    resp = hub.client.post(
        "/api/questions",
        json={
            "question_id": question_id,
            "chunk_id": chunk_id,
            "node_id": "nd_build",
            "session_id": "sess-1",
            "runner_id": "r1",
            "epoch": 1,
            "question": question,
            "options": ["rest", "graphql"],
            "asked_at": "2026-07-13T00:00:00+00:00",
        },
    )
    assert resp.status_code == 201, resp.text


def test_forwarded_question_parks_chunk_and_surfaces(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _claim(hub)
    assert hub.client.get(f"/api/chunks/{chunk_id}").json()["status"] == "running"

    _ask(hub, chunk_id)

    detail = hub.client.get(f"/api/chunks/{chunk_id}").json()
    assert detail["status"] == "waiting_on_human"
    assert [q["question_id"] for q in detail["questions"]] == ["qn_1"]
    assert detail["questions"][0]["options"] == ["rest", "graphql"]

    # GET /questions is the fleet open-question surface (hub status).
    open_resp = hub.client.get("/api/questions")
    open_qs = open_resp.json()
    assert [q["question_id"] for q in open_qs] == ["qn_1"]
    assert_all_timestamps_utc(open_resp.json())  # bzh:utc-instants — asked_at

    # GET /questions/{id} is the runner's answer poll — open until answered.
    poll = hub.client.get("/api/fleet/questions/qn_1").json()
    assert poll["answered"] is False


def test_ask_and_answer_carry_distinct_causes(tmp_path: Path) -> None:
    """The two routes share one call site (``src/winter_fleet/hub/api/questions.py``) —
    asserted separately so a hardcoded or defaulted cause on either route shows up here."""
    hub = build_hub(tmp_path)
    chunk_id = _claim(hub)

    before_ask = int(emitted_events(hub)[-1]["id"])
    _ask(hub, chunk_id)
    ask_frames = [
        json.loads(e["data"]) for e in emitted_events(hub, since=before_ask) if e["event"] == HubEventType.CHUNK_CHANGED
    ]
    assert ask_frames[-1]["cause"] == "question-asked"

    before_answer = int(emitted_events(hub)[-1]["id"])
    answer = hub.client.post("/api/questions/qn_1/answers", json={"answer": "rest"})
    assert answer.status_code == 201, answer.text
    answer_frames = [
        json.loads(e["data"])
        for e in emitted_events(hub, since=before_answer)
        if e["event"] == HubEventType.CHUNK_CHANGED
    ]
    assert answer_frames[-1]["cause"] == "question-answered"


def test_ask_question_normalizes_a_naive_asked_at(tmp_path: Path) -> None:
    """Insurance on the typed route too (``bzh:utc-instants``): ``_parse``
    coerces a naive ``asked_at`` to UTC rather than storing it (and later re-emitting
    it) naive."""
    hub = build_hub(tmp_path)
    chunk_id = _claim(hub)
    _ask(hub, chunk_id, question_id="qn_naive")
    resp = hub.client.post(
        "/api/questions",
        json={
            "question_id": "qn_also_naive",
            "chunk_id": chunk_id,
            "node_id": "nd_build",
            "session_id": "sess-1",
            "runner_id": "r1",
            "epoch": 1,
            "question": "Which API?",
            "options": [],
            "asked_at": "2026-07-13T00:00:00",  # naive — no offset
        },
    )
    assert resp.status_code == 201, resp.text
    poll = hub.client.get("/api/fleet/questions/qn_also_naive").json()
    assert poll["asked_at"] == "2026-07-13T00:00:00+00:00"


def test_question_asked_via_events_batch_lands(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _claim(hub)
    resp = hub.client.post(
        "/api/fleet/events",
        json={
            "runner_id": "r1",
            "facts": [
                {
                    "seq": 5,
                    "kind": "question.asked",
                    "payload": {
                        "question_id": "qn_batch",
                        "chunk_id": chunk_id,
                        "node_id": "nd_build",
                        "session_id": "sess-1",
                        "epoch": 1,
                        "question": "batch?",
                        "options": [],
                        "asked_at": "2026-07-13T00:00:00+00:00",
                    },
                }
            ],
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["applied"] == [5]
    assert hub.client.get(f"/api/chunks/{chunk_id}").json()["status"] == "waiting_on_human"


def test_question_asked_via_events_batch_normalizes_a_naive_asked_at(tmp_path: Path) -> None:
    """Legacy-buffered-payload insurance (``bzh:utc-instants``): a naive
    ``asked_at`` is normalized to UTC."""
    hub = build_hub(tmp_path)
    chunk_id = _claim(hub)
    resp = hub.client.post(
        "/api/fleet/events",
        json={
            "runner_id": "r1",
            "facts": [
                {
                    "seq": 5,
                    "kind": "question.asked",
                    "payload": {
                        "question_id": "qn_legacy",
                        "chunk_id": chunk_id,
                        "node_id": "nd_build",
                        "session_id": "sess-1",
                        "epoch": 1,
                        "question": "batch?",
                        "options": [],
                        "asked_at": "2026-07-13T00:00:00",  # naive — no offset
                    },
                }
            ],
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["applied"] == [5]

    poll = hub.client.get("/api/fleet/questions/qn_legacy").json()
    assert poll["asked_at"] == "2026-07-13T00:00:00+00:00"


def test_answer_first_write_wins_second_gets_409_with_winner(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _claim(hub)
    _ask(hub, chunk_id)

    # `answered_by` in the body is a spoof attempt — the route overwrites it with the
    # resolved session identity, `"operator"` under the default `auth.mode = "none"`.
    first = hub.client.post("/api/questions/qn_1/answers", json={"answer": "rest", "answered_by": "alice"})
    assert first.status_code == 201, first.text
    assert first.json() == {
        "won": True,
        "question_id": "qn_1",
        "answer": "rest",
        "answered_by": "operator",
        "answered_at": first.json()["answered_at"],
    }
    assert_all_timestamps_utc(first.json())  # bzh:utc-instants — answered_at

    second = hub.client.post("/api/questions/qn_1/answers", json={"answer": "graphql", "answered_by": "bob"})
    assert second.status_code == 409, second.text
    body = second.json()
    assert body["won"] is False
    assert body["answered_by"] == "operator"
    assert body["answer"] == "rest"

    # The question row stays on the detail carrying its trail; answered
    # but not yet delivered.
    detail = hub.client.get(f"/api/chunks/{chunk_id}").json()
    assert detail["status"] == "running"
    assert [(q["question_id"], q["answered"], q["answer"], q["delivered"]) for q in detail["questions"]] == [
        ("qn_1", True, "rest", False)
    ]
    assert detail["questions"][0]["delivered_at"] is None
    assert hub.client.get("/api/questions").json() == []
    poll = hub.client.get("/api/fleet/questions/qn_1").json()
    assert poll["answered"] is True
    assert poll["answer"] == "rest"


def _deliver(hub: HubHarness, chunk_id: str, *, question_id: str = "qn_1", seq: int = 9):
    """Push the runner's ``answer.delivered`` fact."""
    return hub.client.post(
        "/api/fleet/events",
        json={
            "runner_id": "r1",
            "facts": [
                {"seq": seq, "kind": "answer.delivered", "payload": {"chunk_id": chunk_id, "question_id": question_id}}
            ],
        },
    )


def test_answer_delivered_fact_is_accepted(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _claim(hub)
    _ask(hub, chunk_id)
    hub.client.post("/api/questions/qn_1/answers", json={"answer": "rest"})
    resp = _deliver(hub, chunk_id)
    assert resp.status_code == 200, resp.text
    assert resp.json()["applied"] == [9]
    assert resp.json()["rejected"] == []


def test_answer_delivered_surfaces_the_return_trip_on_the_question_view(tmp_path: Path) -> None:
    """The delivered fact is *readable*, not merely stored."""
    hub = build_hub(tmp_path)
    chunk_id = _claim(hub)
    _ask(hub, chunk_id)
    hub.client.post("/api/questions/qn_1/answers", json={"answer": "rest"})
    assert _deliver(hub, chunk_id).status_code == 200

    detail = hub.client.get(f"/api/chunks/{chunk_id}").json()
    question = detail["questions"][0]
    assert question["delivered"] is True
    assert question["delivered_at"] is not None
    assert_all_timestamps_utc(detail["questions"])  # bzh:utc-instants — delivered_at

    # The runner's own answer poll carries it too.
    assert hub.client.get("/api/fleet/questions/qn_1").json()["delivered"] is True


def test_a_replayed_delivery_keeps_the_first_delivered_at(tmp_path: Path) -> None:
    """``answer_deliveries`` is append-only with no per-question uniqueness, so the view
    reads the **earliest** row: a second delivery is a re-delivery, not a correction of
    when the agent actually woke."""
    hub = build_hub(tmp_path)
    chunk_id = _claim(hub)
    _ask(hub, chunk_id)
    hub.client.post("/api/questions/qn_1/answers", json={"answer": "rest"})
    assert _deliver(hub, chunk_id, seq=9).status_code == 200
    first = hub.client.get(f"/api/chunks/{chunk_id}").json()["questions"][0]["delivered_at"]

    hub.clock.advance(timedelta(minutes=1))
    # A fresh seq, so the high-water mark does not dedupe it — a genuine second row.
    assert _deliver(hub, chunk_id, seq=10).status_code == 200

    questions = hub.client.get(f"/api/chunks/{chunk_id}").json()["questions"]
    # Exactly one row back, not one per delivery: the read pre-aggregates deliveries to
    # the earliest instant per question, so a second row cannot multiply the question.
    assert [q["question_id"] for q in questions] == ["qn_1"]
    assert questions[0]["delivered_at"] == first


def test_landing_a_delivered_fact_publishes_chunk_changed_for_the_trail(tmp_path: Path) -> None:
    """AC 2 — the delivered trail refreshes off the existing ``chunk-changed`` frame, with
    no event type of its own. See ``hub-live-updates.spec.ts`` for the client half."""
    hub = build_hub(tmp_path)
    chunk_id = _claim(hub)
    _ask(hub, chunk_id)
    hub.client.post("/api/questions/qn_1/answers", json={"answer": "rest"})
    before = int(emitted_events(hub)[-1]["id"])
    status_before = hub.client.get(f"/api/chunks/{chunk_id}").json()["status"]

    assert _deliver(hub, chunk_id).status_code == 200

    published = emitted_events(hub, since=before)
    frames = [(e["event"], json.loads(e["data"])) for e in published]
    # The delivery emits only this one frame — a regression adding a second shows up here.
    assert [event for event, _ in frames] == [HubEventType.CHUNK_CHANGED]
    data = frames[0][1]
    assert data["chunk_id"] == chunk_id
    # It genuinely carries no news by itself: the status is unchanged across the delivery
    # — cause names the fact that drove the frame regardless.
    assert data["status"] == status_before
    assert data["prev_status"] == status_before
    assert data["cause"] == "question-answered"
    assert hub.client.get(f"/api/chunks/{chunk_id}").json()["status"] == status_before


def test_each_question_carries_its_own_delivery_instant(tmp_path: Path) -> None:
    """Two questions on one chunk, delivered at different times, keep their own delivery
    instants; an undelivered third stays undelivered."""
    hub = build_hub(tmp_path)
    chunk_id = _claim(hub)
    for qid in ("qn_1", "qn_2", "qn_3"):
        _ask(hub, chunk_id, question_id=qid)
        hub.client.post(f"/api/questions/{qid}/answers", json={"answer": qid})

    assert _deliver(hub, chunk_id, question_id="qn_1", seq=20).status_code == 200
    hub.clock.advance(timedelta(minutes=5))
    assert _deliver(hub, chunk_id, question_id="qn_2", seq=21).status_code == 200
    # qn_3 is answered but never delivered.

    by_id = {q["question_id"]: q for q in hub.client.get(f"/api/chunks/{chunk_id}").json()["questions"]}
    assert [by_id[q]["delivered"] for q in ("qn_1", "qn_2", "qn_3")] == [True, True, False]
    assert by_id["qn_3"]["delivered_at"] is None
    assert by_id["qn_1"]["delivered_at"] != by_id["qn_2"]["delivered_at"]
    assert by_id["qn_1"]["delivered_at"] < by_id["qn_2"]["delivered_at"]


def test_every_question_read_derives_delivery_the_same_way(tmp_path: Path) -> None:
    """A delivery is derived, never assumed away, on all three question reads — and a
    delivery reported against a question with no answer is rejected, so none reads delivered."""
    hub = build_hub(tmp_path)
    chunk_id = _claim(hub)
    _ask(hub, chunk_id)
    # Deliberately no answer: the delivery is reported against a still-open question.
    delivered = _deliver(hub, chunk_id)
    assert delivered.status_code == 200
    assert delivered.json()["rejected"] == [9]

    still_open = hub.client.get("/api/questions").json()
    assert [q["question_id"] for q in still_open] == ["qn_1"], "no answer row, so it is still open"
    on_detail = hub.client.get(f"/api/chunks/{chunk_id}").json()["questions"][0]
    poll = hub.client.get("/api/fleet/questions/qn_1").json()

    assert [still_open[0]["answered"], on_detail["answered"], poll["answered"]] == [False, False, False]
    assert [still_open[0]["delivered"], on_detail["delivered"], poll["delivered"]] == [False, False, False]


def test_question_on_unknown_chunk_is_404(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    resp = hub.client.post(
        "/api/questions",
        json={
            "question_id": "qn_x",
            "chunk_id": "ch_missing",
            "runner_id": "r1",
            "epoch": 1,
            "question": "?",
            "asked_at": "2026-07-13T00:00:00+00:00",
        },
    )
    assert resp.status_code == 404


def test_a_restart_after_the_answer_supersedes_its_delivery(tmp_path: Path) -> None:
    """The asking session ends at the restart, so the answer's return trip to it is refused:
    ``answer.delivered`` rejected, and ``delivered_at`` never stamped."""
    hub = build_hub(tmp_path)
    chunk_id = _claim(hub)
    report_lease(hub, chunk_id, epoch=1, seq=1)
    _ask(hub, chunk_id)
    assert hub.client.post("/api/questions/qn_1/answers", json={"answer": "rest"}).status_code == 201
    assert hub.client.post(f"/api/chunks/{chunk_id}/restart", json={}).status_code == 202

    resp = _deliver(hub, chunk_id)

    assert resp.status_code == 200, resp.text
    assert resp.json()["applied"] == []
    assert resp.json()["rejected"] == [9]
    question = hub.client.get(f"/api/chunks/{chunk_id}").json()["questions"][0]
    assert question["delivered"] is False
    assert question["delivered_at"] is None


@pytest.mark.parametrize("end", ["stop", "complete"])
def test_an_answer_on_an_ended_chunk_is_refused_and_the_question_stays_unanswered(tmp_path: Path, end: str) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _claim(hub)
    _ask(hub, chunk_id)
    chunk = hub.default_adapter(IReadChunkRecordRepository).get(chunk_id)
    assert chunk is not None
    if end == "stop":
        hub.default_adapter(StopService).stop(chunk, by=person("operator"))
    else:
        hub.default_adapter(CompleteService).complete(chunk, by=person("operator"))
    assert hub.client.get(f"/api/chunks/{chunk_id}").json()["status"] == ("stopped" if end == "stop" else "done")

    resp = hub.client.post("/api/questions/qn_1/answers", json={"answer": "rest"})

    assert resp.status_code == 409, resp.text
    poll = hub.client.get("/api/fleet/questions/qn_1").json()
    assert poll["answered"] is False
    assert poll["answer"] is None


def test_answer_delivered_for_an_unknown_question_is_rejected_and_the_mark_stays(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _claim(hub)

    resp = _deliver(hub, chunk_id, question_id="qn_missing")

    assert resp.status_code == 200, resp.text
    assert (resp.json()["applied"], resp.json()["rejected"]) == ([], [9])
    assert resp.json()["high_water"] == 0


def test_answer_delivered_naming_another_chunk_is_rejected(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _claim(hub)
    _ask(hub, chunk_id)
    hub.client.post("/api/questions/qn_1/answers", json={"answer": "rest"})

    resp = _deliver(hub, "ch_other")

    assert (resp.json()["applied"], resp.json()["rejected"]) == ([], [9])
    assert hub.client.get(f"/api/chunks/{chunk_id}").json()["questions"][0]["delivered"] is False


def _delivery_rows(hub: HubHarness) -> int:
    table = s.answer_deliveries
    with hub.engine.begin() as conn:
        return conn.execute(hub_scoped(sa.select(sa.func.count()).select_from(table))).scalar_one()


def _restart_after_landing(monkeypatch: pytest.MonkeyPatch, commit: Callable[[], None]) -> None:
    """Run ``commit`` once, when the next unit opens — after the ingest built its landing, before the unit decides."""
    original: Callable[..., Any] = HubTransactions.begin
    armed = [True]

    def begin(self: HubTransactions) -> Any:
        if armed:
            armed.clear()
            commit()
        return original(self)

    monkeypatch.setattr(HubTransactions, "begin", begin)


def _answered(hub: HubHarness) -> str:
    chunk_id = _claim(hub)
    report_lease(hub, chunk_id, epoch=1, seq=1)
    _ask(hub, chunk_id)
    assert hub.client.post("/api/questions/qn_1/answers", json={"answer": "rest"}).status_code == 201
    return chunk_id


def _restart(hub: HubHarness, chunk_id: str) -> Callable[[], None]:
    def restart() -> None:
        assert hub.client.post(f"/api/chunks/{chunk_id}/restart", json={}).status_code == 202

    return restart


def test_a_restart_after_the_landing_is_built_rejects_a_first_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _answered(hub)
    _restart_after_landing(monkeypatch, _restart(hub, chunk_id))

    resp = _deliver(hub, chunk_id)

    assert (resp.json()["applied"], resp.json()["rejected"]) == ([], [9])
    assert resp.json()["high_water"] == 1
    assert _delivery_rows(hub) == 0


def test_a_restart_after_the_landing_is_built_rejects_a_replay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _answered(hub)
    assert _deliver(hub, chunk_id, seq=9).json()["applied"] == [9]
    _restart_after_landing(monkeypatch, _restart(hub, chunk_id))

    resp = _deliver(hub, chunk_id, seq=10)

    assert (resp.json()["applied"], resp.json()["rejected"]) == ([], [10])
    assert resp.json()["high_water"] == 9
    assert _delivery_rows(hub) == 1


def test_the_delivery_decision_reads_on_the_token_the_chunk_lock_returned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = build_hub(tmp_path)
    chunk_id = _answered(hub)
    seen: list[tuple[str, object]] = []

    def spy(cls: type, name: str) -> None:
        original = getattr(cls, name)

        def wrapper(self: object, *args: Any, **kwargs: Any) -> Any:
            seen.append((name, kwargs.get("transaction")))
            return original(self, *args, **kwargs)

        monkeypatch.setattr(cls, name, wrapper)

    spy(ChunkQuestionsStore, "get_question")
    spy(ChunkFactsStore, "load_facts")
    spy(ChunkQuestionsStore, "record_answer_delivered")
    resp = _deliver(hub, chunk_id)

    assert resp.json()["applied"] == [9]
    tokens = {id(token) for _, token in seen[-3:]}
    assert [name for name, _ in seen[-3:]] == ["get_question", "load_facts", "record_answer_delivered"]
    assert len(tokens) == 1 and all(token is not None for _, token in seen[-3:])
