from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime
from typing import Any

import httpx2
import pytest
from click.testing import CliRunner

from tests.support.worker_http import bind_transport
from winter_fleet.foundation.clock import SystemClock
from winter_fleet.runner.cli.traces import traces_group
from winter_fleet.wire.traces import (
    TRACE_REPLAY_FAILED,
    TRACE_REPLAY_UNAVAILABLE,
    TRACE_REPLAY_WINDOW_REFUSED,
)

_STATUS: dict[str, Any] = {
    "state": "disabled",
    "endpoint": None,
    "rejected_setting": None,
    "rejected_value": None,
    "cursor_at": None,
    "lag_seconds": None,
    "last_export_at": None,
    "last_export_span_count": None,
    "last_error_at": None,
    "last_error_message": None,
    "last_error_ongoing": False,
    "replay_max_window_seconds": 86400,
    "extra": "kept",
}


class _Daemon:
    def get(self, path: str) -> httpx2.Response:
        return httpx2.Response(200, json=_STATUS)

    def post(self, path: str) -> httpx2.Response:
        return httpx2.Response(200, json={"leases": 2, "spans": 3, "batches": 1, "dry_run": True})

    def answer(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/api/host/runners":
            return httpx2.Response(
                200, json={"items": [{"runner_id": "rn_1", "name": "r", "state": "serving", "served": True}]}
            )
        if request.method == "GET":
            return self.get(request.url.path)
        return self.post(request.url.path)


def _invoke(daemon: _Daemon, args: list[str], url: str = "http://runner") -> Any:
    bound = bind_transport(daemon.answer)
    return CliRunner().invoke(traces_group, [*args, "--runner-url", url], obj=bound.collaborators)


def test_traces_json_stdout_baselines() -> None:
    status = _invoke(_Daemon(), ["status", "--json"])
    assert status.exit_code == 0, status.output
    assert status.stdout == json.dumps(_STATUS, indent=2) + "\n"
    replay = _invoke(
        _Daemon(),
        ["replay", "--since", "2020-01-01T00:00:00Z", "--until", "2020-01-01T01:00:00Z", "--dry-run", "--json"],
    )
    assert replay.exit_code == 0, replay.output
    assert replay.stdout == (
        '{\n  "leases": 2,\n  "spans": 3,\n  "batches": 1,\n  "windows": 1,\n  "dry_run": true\n}\n'
    )


def test_replay_splits_fall_back_by_elapsed_time(monkeypatch: pytest.MonkeyPatch) -> None:
    requests: list[dict[str, Any]] = []

    class Recording(_Daemon):
        def answer(self, request: httpx2.Request) -> httpx2.Response:
            if request.method == "POST":
                requests.append(json.loads(request.content))
            return super().answer(request)

    original = os.environ.get("TZ")

    def now(self: SystemClock) -> datetime:
        return datetime(2026, 11, 3, tzinfo=UTC)

    monkeypatch.setattr(SystemClock, "now", now)
    try:
        os.environ["TZ"] = "America/Chicago"
        time.tzset()
        result = _invoke(Recording(), ["replay", "--since", "2026-11-01", "--until", "2026-11-02"])
    finally:
        if original is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = original
        time.tzset()

    assert result.exit_code == 0, result.output
    assert requests == [
        {"since": "2026-11-01T05:00:00+00:00", "until": "2026-11-02T05:00:00+00:00", "dry_run": False},
        {"since": "2026-11-02T05:00:00+00:00", "until": "2026-11-02T06:00:00+00:00", "dry_run": False},
    ]


@pytest.mark.parametrize("as_json", [False, True])
def test_status_rejects_invalid_response_before_output(as_json: bool) -> None:
    class Invalid(_Daemon):
        def get(self, path: str) -> httpx2.Response:
            return httpx2.Response(200, json={"state": "disabled", "secret": "do-not-print"})

    result = _invoke(Invalid(), ["status", *(["--json"] if as_json else [])], "http://user:secret@runner:8431")
    assert result.exit_code != 0
    assert result.stdout == ""
    assert "unreadable answer" in result.stderr
    assert (
        "GET /runners/rn_1/api/traces/status: unreadable answer from the runner at http://runner:8431" in result.stderr
    )
    assert "secret" not in result.output
    assert "do-not-print" not in result.output


def test_replay_rejects_later_invalid_response_without_progress() -> None:
    class Invalid(_Daemon):
        calls = 0

        def post(self, path: str) -> httpx2.Response:
            self.calls += 1
            if self.calls == 2:
                return httpx2.Response(
                    200, json={"secret": "do-not-print"}, request=httpx2.Request("POST", "http://runner/")
                )
            return super().post(path)

    result = _invoke(Invalid(), ["replay", "--since", "2020-01-01T00:00:00Z", "--until", "2020-01-03T00:00:00Z"])
    assert result.exit_code != 0
    assert result.stdout == ""
    assert "unreadable answer" in result.stderr
    assert "window 2 of 2" in result.stderr
    assert "POST /runners/rn_1/api/traces/replay: unreadable answer from the runner at http://runner" in result.stderr
    assert "resume with --since" in result.stderr
    assert "window 1 of 2" not in result.stderr
    assert "do-not-print" not in result.output


@pytest.mark.parametrize("width", [0, -1])
def test_replay_rejects_unusable_window_width(width: int) -> None:
    class Invalid(_Daemon):
        def get(self, path: str) -> httpx2.Response:
            return httpx2.Response(200, json={**_STATUS, "replay_max_window_seconds": width})

    result = _invoke(Invalid(), ["replay", "--since", "2020-01-01T00:00:00Z", "--until", "2020-01-02T00:00:00Z"])
    assert result.exit_code != 0
    assert result.stdout == ""
    assert f"the server reports a replay window of {width}s; it must be at least 1s" in result.stderr


@pytest.mark.parametrize(
    ("status_code", "body"),
    [(200, {"detail": "secret"}), (502, {"type": TRACE_REPLAY_FAILED, "detail": "secret"})],
)
def test_replay_rejects_invalid_window_body(status_code: int, body: dict[str, Any]) -> None:
    class Invalid(_Daemon):
        def post(self, path: str) -> httpx2.Response:
            return httpx2.Response(status_code, json=body, request=httpx2.Request("POST", "http://runner/"))

    result = _invoke(
        Invalid(), ["replay", "--since", "2020-01-01T00:00:00Z", "--until", "2020-01-01T01:00:00Z", "--json"]
    )
    assert result.exit_code != 0
    assert result.stdout == ""
    assert "unreadable answer" in result.stderr
    assert "secret" not in result.output
    assert "POST /runners/rn_1/api/traces/replay: unreadable answer from the runner at http://runner" in result.stderr
    assert "window 1 of 1; resume with --since" in result.stderr


_FAILURE = {
    "type": TRACE_REPLAY_FAILED,
    "title": "trace replay failed",
    "status": 502,
    "detail": "collector down",
    "instance": "/runners/rn_1/api/traces/replay",
    "leases": 1,
    "spans": 4,
    "batches": 2,
}


@pytest.mark.parametrize(
    ("status_code", "body", "said"),
    [
        (502, _FAILURE, "collector down (told 1 leases, 4 spans in 2 batches before it stopped;"),
        (409, {"type": TRACE_REPLAY_UNAVAILABLE, "detail": "tracing is off"}, "replay unavailable: tracing is off ("),
        (422, {"type": TRACE_REPLAY_WINDOW_REFUSED, "detail": "too wide"}, "window refused: too wide ("),
    ],
)
def test_replay_names_each_typed_refusal_and_the_since_to_resume_from(
    status_code: int, body: dict[str, Any], said: str
) -> None:
    class Refusing(_Daemon):
        def post(self, path: str) -> httpx2.Response:
            return httpx2.Response(status_code, json=body)

    result = _invoke(Refusing(), ["replay", "--since", "2020-01-01T00:00:00Z", "--until", "2020-01-01T01:00:00Z"])

    assert result.exit_code == 1
    assert said in result.stderr
    assert "window 1 of 1; resume with --since" in result.stderr


@pytest.mark.parametrize("status_code", [409, 422, 502])
def test_replay_shows_an_untyped_refusal_in_the_runners_own_words(status_code: int) -> None:
    class Refusing(_Daemon):
        def post(self, path: str) -> httpx2.Response:
            return httpx2.Response(status_code, json={"detail": "the runner's reason"})

    result = _invoke(Refusing(), ["replay", "--since", "2020-01-01T00:00:00Z", "--until", "2020-01-01T01:00:00Z"])

    assert result.exit_code == 1
    assert "traces replay: the runner's reason (window 1 of 1; resume with --since" in result.stderr
    assert "replay unavailable" not in result.stderr
    assert "window refused" not in result.stderr
    assert "told" not in result.stderr
