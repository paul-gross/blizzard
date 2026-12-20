"""``blizzard hub decision resolve`` and ``blizzard hub question answer`` against a refusing
server (unit tier, client stubbed): a 409 typed as already resolved or answered reads as a lost
first-write-wins race, and any other 409 — a gate or question already closed — surfaces the server's detail."""

from __future__ import annotations

from typing import Any

from tests.support.worker_http import bind_stubs
from winter_fleet.hub.cli import hub as hub_group
from winter_fleet.wire.decision import DECISION_ALREADY_RESOLVED
from winter_fleet.wire.question import QUESTION_ALREADY_ANSWERED


class _FakeResponse:
    def __init__(self, status_code: int, payload: object) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self) -> object:
        return self._payload


def _invoke(payload: object, args: list[str]) -> Any:
    def fake_post(url: str, **_: object) -> _FakeResponse:
        return _FakeResponse(409, payload)

    bound = bind_stubs(post=fake_post)
    return bound.runner.invoke(hub_group, args)


def test_a_lost_resolution_race_names_the_winner() -> None:
    payload = {
        "type": DECISION_ALREADY_RESOLVED,
        "detail": "decision already resolved",
        "decision_id": "dec_1",
        "already_resolved_by": "alice",
        "choice": "yes",
    }
    result = _invoke(payload, ["decision", "resolve", "dec_1", "no"])
    assert result.exit_code != 0
    assert "already resolved by alice" in result.output


def test_a_closed_decision_surfaces_the_servers_detail() -> None:
    payload = {"detail": "decision dec_1 closed: chunk ch_1 is stopped"}
    result = _invoke(payload, ["decision", "resolve", "dec_1", "no"])
    assert result.exit_code != 0
    assert "decision dec_1 closed: chunk ch_1 is stopped" in result.output
    assert "already resolved by" not in result.output


def test_a_lost_answer_race_names_the_winner() -> None:
    payload = {
        "type": QUESTION_ALREADY_ANSWERED,
        "detail": "question already answered",
        "won": False,
        "question_id": "qn_1",
        "answer": "use main",
        "answered_by": "alice",
        "answered_at": "2026-01-01T00:00:00Z",
    }
    result = _invoke(payload, ["question", "answer", "qn_1", "use dev"])
    assert result.exit_code != 0
    assert "already answered by alice: 'use main'" in result.output


def test_a_closed_question_surfaces_the_servers_detail() -> None:
    payload = {"detail": "question qn_1 closed: chunk ch_1 is done"}
    result = _invoke(payload, ["question", "answer", "qn_1", "use dev"])
    assert result.exit_code != 0
    assert "question qn_1 closed: chunk ch_1 is done" in result.output
    assert "already answered by" not in result.output
