"""Restart answers are first-write-wins and batched in the restart transaction."""

from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from tests.support.chunk_questions import ask_question
from tests.support.scaffolding import (
    build_hub,
    chunk_stores,
    chunk_unit,
    count_queries,
    hub_scoped,
    hub_store_connections,
)
from winter_fleet.foundation.store import batching
from winter_fleet.hub.store import schema as s


def test_restart_answers_batch_and_preserve_existing_answers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = build_hub(tmp_path)
    chunk_id = ask_question(hub, question_id="qn_0")
    for i in range(1, 9):
        response = hub.client.post(
            "/api/questions",
            json={
                "question_id": f"qn_{i}",
                "chunk_id": chunk_id,
                "node_id": "nd_build",
                "session_id": "sess-1",
                "runner_id": "r1",
                "epoch": 1,
                "question": "Which API?",
                "options": [],
                "asked_at": "2026-07-13T00:00:00+00:00",
            },
        )
        assert response.status_code == 201, response.text
    movement = chunk_stores(hub.engine, hub.clock).movement
    connections = hub_store_connections(hub.engine)
    at = hub.clock.now()

    def restart(ids: list[str], by: str = "first") -> None:
        with chunk_unit(connections, chunk_id) as tx:
            movement.record_restart(
                chunk_id,
                from_node_id="nd_build",
                to_node_id="nd_build",
                by=by,
                at=at if by == "first" else at + timedelta(seconds=1),
                answered_question_ids=ids,
                answer=by,
                waiting=(),
                transaction=tx,
                starts_next=False,
            )

    one = count_queries(hub.engine, lambda: restart(["qn_0"]))
    many = count_queries(hub.engine, lambda: restart(["qn_1", "qn_2", "qn_3"]))
    assert one == many
    monkeypatch.setattr(batching, "BATCH_SIZE", 2)
    one_batch = count_queries(hub.engine, lambda: restart(["qn_4", "qn_5"], "second"))
    two_batches = count_queries(hub.engine, lambda: restart(["qn_6", "qn_7", "qn_8"], "second"))
    assert two_batches == one_batch + 2  # one read and one executemany insert per batch
    restart(["qn_0", "qn_4", "qn_4", "qn_5", "qn_6", "qn_7", "qn_8"], "second")
    with hub.engine.connect() as conn:
        rows = conn.execute(hub_scoped(select(s.question_answers))).all()
    answers = {row.question_id: (row.answer, row.answered_by, row.answered_at) for row in rows}
    assert len(answers) == 9
    assert answers["qn_0"] == ("first", "first", at)
    assert all(answers[f"qn_{i}"] == ("second", "second", at + timedelta(seconds=1)) for i in range(4, 9))


def test_restart_answers_roll_back_with_restart(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = ask_question(hub)
    movement = chunk_stores(hub.engine, hub.clock).movement
    with pytest.raises(RuntimeError), chunk_unit(hub_store_connections(hub.engine), chunk_id) as tx:
        movement.record_restart(
            chunk_id,
            from_node_id="nd_build",
            to_node_id="nd_build",
            by="operator",
            at=hub.clock.now(),
            answered_question_ids=["qn_1"],
            answer="yes",
            waiting=(),
            transaction=tx,
            starts_next=False,
        )
        raise RuntimeError("abort")
    with hub.engine.connect() as conn:
        assert conn.execute(hub_scoped(select(s.question_answers))).all() == []
        assert conn.execute(hub_scoped(select(s.chunk_restarts))).all() == []
