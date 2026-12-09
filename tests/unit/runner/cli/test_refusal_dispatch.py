"""The runner verbs that dispatch a refusal on its problem ``type`` (unit tier): a typed refusal takes the verb's own
wording, and an untyped body with the same status takes the one shared path — the runner's own message, exit 1."""

from __future__ import annotations

from typing import Any

import httpx2
import pytest
from click.testing import Result

from blizzard.runner.cli import runner as runner_group
from blizzard.wire.requeue import CHUNK_NOT_REQUEUEABLE, REQUEUE_BLOCKED_BY_TAKEOVER
from blizzard.wire.runner_selftest import UNKNOWN_HARNESS
from blizzard.wire.takeover import (
    CHUNK_NOT_TAKEABLE,
    LIVE_WORKER_CONFLICT,
    SUBMISSION_PENDING,
    TAKEOVER_ENDED,
    TAKEOVER_NOT_FOUND,
    TAKEOVER_OWNER_UNAVAILABLE,
)
from tests.support.worker_http import bind_transport

_URL = "http://runner.local:8500"
_RUNNERS = {"items": [{"name": "local", "runner_id": "rn_1", "state": "serving", "served": True}]}
_OPEN = {"items": [{"takeover_id": "tko_1", "chunk_id": "ch_1", "held_since": "2026-07-17T12:00:00Z"}]}


def _invoke(refusal: httpx2.Response, *argv: str, url: str = _URL) -> Result:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/api/host/runners":
            return httpx2.Response(200, json=_RUNNERS)
        if request.method == "GET" and request.url.path == "/runners/rn_1/api/takeovers":
            return httpx2.Response(200, json=_OPEN)
        return refusal

    return bind_transport(handler).runner.invoke(runner_group, [*argv, "--runner-url", url])


def _body(kind: str | None, detail: str = "the runner's reason") -> dict[str, Any]:
    return {"detail": detail, **({"type": kind} if kind else {})}


@pytest.mark.parametrize(
    ("argv", "status", "kind", "said"),
    [
        (("requeue", "ch_1"), 409, REQUEUE_BLOCKED_BY_TAKEOVER, "requeue: chunk ch_1 was not requeued: "),
        (("requeue", "ch_1"), 409, CHUNK_NOT_REQUEUEABLE, "requeue: chunk ch_1 was not requeued: "),
        (("selftest", "nope"), 422, UNKNOWN_HARNESS, "selftest: no coding harness 'nope': "),
        (("takeover", "ch_1"), 409, CHUNK_NOT_TAKEABLE, "takeover: chunk ch_1 was not taken over: "),
        (("takeover", "ch_1"), 409, LIVE_WORKER_CONFLICT, "takeover: chunk ch_1 was not taken over: "),
        (("takeover", "ch_1"), 409, SUBMISSION_PENDING, "takeover: chunk ch_1 was not taken over: "),
        (("takeover", "ch_1"), 409, TAKEOVER_OWNER_UNAVAILABLE, "takeover: chunk ch_1 was not taken over: "),
        (("takeover", "ch_1", "--end"), 404, TAKEOVER_NOT_FOUND, "takeover: chunk ch_1 has no takeover tko_1: "),
    ],
)
def test_a_typed_refusal_takes_the_verbs_own_wording(argv: tuple[str, ...], status: int, kind: str, said: str) -> None:
    result = _invoke(httpx2.Response(status, json=_body(kind)), *argv)

    assert result.exit_code == 1, result.output
    assert f"{said}the runner's reason" in result.output


def test_a_takeover_ended_elsewhere_exits_0() -> None:
    result = _invoke(httpx2.Response(404, json=_body(TAKEOVER_ENDED)), "takeover", "ch_1", "--end")

    assert result.exit_code == 0, result.output
    assert "takeover tko_1 on chunk ch_1 was already ended elsewhere" in result.output


@pytest.mark.parametrize(
    ("argv", "status", "verb"),
    [
        (("requeue", "ch_1"), 409, "requeue"),
        (("selftest", "nope"), 422, "selftest"),
        (("takeover", "ch_1"), 409, "takeover"),
        (("takeover", "ch_1", "--end"), 404, "takeover"),
    ],
)
def test_an_untyped_refusal_takes_the_shared_path(argv: tuple[str, ...], status: int, verb: str) -> None:
    result = _invoke(httpx2.Response(status, json=_body(None)), *argv)

    assert result.exit_code == 1, result.output
    assert result.output == f"Error: {verb}: the runner's reason\n"


def test_a_refusal_with_no_message_names_the_http_error() -> None:
    result = _invoke(httpx2.Response(409), "requeue", "ch_1")

    assert result.exit_code == 1, result.output
    assert result.output == f"Error: requeue: the runner at {_URL} refused the request (409 Conflict)\n"


def test_a_refusal_with_no_message_keeps_the_urls_credentials_out() -> None:
    result = _invoke(httpx2.Response(409), "requeue", "ch_1", url="http://user:sekret@runner.local:8500")

    assert result.exit_code == 1, result.output
    assert result.output == f"Error: requeue: the runner at {_URL} refused the request (409 Conflict)\n"
