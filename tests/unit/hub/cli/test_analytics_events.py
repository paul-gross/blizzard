"""``blizzard hub analytics events`` — a pure client of
``GET /api/analytics/events``/``/events/ndjson`` driven with the client factory stubbed
(unit tier): the three output modes, the incompatible-flag guards, the local→UTC
``--since``/``--until`` conversion, and the bare 401/403 messages."""

from __future__ import annotations

import contextlib
import json
import os
import time
from collections.abc import Generator, Iterator

import httpx2
import pytest

from tests.support.worker_http import bind_stubs
from winter_fleet.hub.cli import hub as hub_group

_EVENT: dict[str, object] = {
    "id": 1,
    "kind": "file_read",
    "subject": "src/a.py",
    "tool": "Read",
    "payload": {},
    "chunk_id": "ch_1",
    "node_id": "nd_build",
    "epoch": 1,
    "spawn_generation": 1,
    "graph_id": "gr_1",
    "depth": 0,
    "agent_type": None,
    "occurred_at": "2026-08-12T09:00:00+00:00",
    "harness_id": None,
    "harness_version": None,
    "model": None,
    "effort": None,
}


class _FakeResponse:
    def __init__(self, status_code: int, payload: object | None = None) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self) -> object:
        if self._payload is None:
            raise ValueError("no JSON body")
        return self._payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            request = httpx2.Request("GET", "http://hub.test")
            raise httpx2.HTTPStatusError(
                "error", request=request, response=httpx2.Response(self.status_code, request=request)
            )


class _FakeStreamResponse(_FakeResponse):
    def __init__(self, status_code: int, lines: list[str] | None = None, payload: object | None = None) -> None:
        super().__init__(status_code, payload)
        self._lines = lines or []

    def read(self) -> None:
        pass

    def iter_lines(self) -> Iterator[str]:
        yield from self._lines


def _stream_returning(resp: _FakeStreamResponse):
    @contextlib.contextmanager
    def fake_stream(method: str, url: str, **kwargs: object) -> Generator[_FakeStreamResponse]:
        yield resp

    return fake_stream


@contextlib.contextmanager
def _local_timezone(tz: str) -> Generator[None]:
    original = os.environ.get("TZ")
    os.environ["TZ"] = tz
    time.tzset()
    try:
        yield
    finally:
        if original is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = original
        time.tzset()


# --- the three output modes -----------------------------------------------------


def test_default_output_is_a_human_table() -> None:
    bound = bind_stubs(get=lambda *a, **k: _FakeResponse(200, {"events": [_EVENT], "next_cursor": None}))

    result = bound.runner.invoke(hub_group, ["analytics", "events"])

    assert result.exit_code == 0, result.output
    assert "src/a.py" in result.output
    assert "tool=Read" in result.output
    assert "{" not in result.output  # not raw JSON


def test_json_prints_the_raw_envelope_including_next_cursor() -> None:
    body = {"events": [_EVENT], "next_cursor": "cur_2"}
    bound = bind_stubs(get=lambda *a, **k: _FakeResponse(200, body))

    result = bound.runner.invoke(hub_group, ["analytics", "events", "--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == body


def test_ndjson_streams_every_line_to_stdout() -> None:
    resp = _FakeStreamResponse(200, lines=['{"id": 1}', '{"id": 2}'])
    bound = bind_stubs(
        stream=_stream_returning(resp), get=lambda *a, **k: pytest.fail("--ndjson must not hit the paged route")
    )

    result = bound.runner.invoke(hub_group, ["analytics", "events", "--ndjson"])

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == ['{"id": 1}', '{"id": 2}']


# --- the incompatible-flag guards ------------------------------------------------


def test_ndjson_rejects_json() -> None:
    bound = bind_stubs(stream=lambda *a, **k: pytest.fail("must not reach the hub"))

    result = bound.runner.invoke(hub_group, ["analytics", "events", "--ndjson", "--json"])

    assert result.exit_code != 0
    assert "--ndjson is incompatible with --json" in result.output


def test_ndjson_rejects_cursor() -> None:
    bound = bind_stubs(stream=lambda *a, **k: pytest.fail("must not reach the hub"))

    result = bound.runner.invoke(hub_group, ["analytics", "events", "--ndjson", "--cursor", "cur_1"])

    assert result.exit_code != 0
    assert "--ndjson is incompatible with --cursor" in result.output


def test_ndjson_rejects_limit() -> None:
    bound = bind_stubs(stream=lambda *a, **k: pytest.fail("must not reach the hub"))

    result = bound.runner.invoke(hub_group, ["analytics", "events", "--ndjson", "--limit", "10"])

    assert result.exit_code != 0
    assert "--ndjson is incompatible with --limit" in result.output


# --- filter round-trip (params reach the client call) ---------------------------------


def test_every_filter_flag_becomes_a_query_param() -> None:
    calls: list[dict[str, str]] = []

    def fake_get(url: str, *, params: dict[str, str] | None = None, timeout: float, **_: object) -> _FakeResponse:
        calls.append(params or {})
        return _FakeResponse(200, {"events": [], "next_cursor": None})

    bound = bind_stubs(get=fake_get)

    result = bound.runner.invoke(
        hub_group,
        [
            "analytics",
            "events",
            "--graph",
            "gr_1",
            "--source",
            "default",
            "--extractor-version",
            "v2",
            "--kind",
            "file_read",
            "--tool",
            "Read",
            "--subject-prefix",
            "src/",
            "--node",
            "nd_build",
            "--cursor",
            "cur_1",
            "--limit",
            "10",
        ],
    )

    assert result.exit_code == 0, result.output
    assert calls[0] == {
        "graph_id": "gr_1",
        "source": "default",
        "extractor_version": "v2",
        "kind": "file_read",
        "tool": "Read",
        "subject_prefix": "src/",
        "node_id": "nd_build",
        "cursor": "cur_1",
        "limit": "10",
    }


def test_the_default_limit_is_200_when_not_given() -> None:
    calls: list[dict[str, str]] = []

    def fake_get(url: str, *, params: dict[str, str] | None = None, timeout: float, **_: object) -> _FakeResponse:
        calls.append(params or {})
        return _FakeResponse(200, {"events": [], "next_cursor": None})

    bound = bind_stubs(get=fake_get)

    result = bound.runner.invoke(hub_group, ["analytics", "events"])

    assert result.exit_code == 0, result.output
    assert calls[0]["limit"] == "200"


# --- --since/--until cross the boundary UTC-aware --------------------------------


def test_since_and_until_convert_the_operators_local_time_to_utc() -> None:
    calls: list[dict[str, str]] = []

    def fake_get(url: str, *, params: dict[str, str] | None = None, timeout: float, **_: object) -> _FakeResponse:
        calls.append(params or {})
        return _FakeResponse(200, {"events": [], "next_cursor": None})

    bound = bind_stubs(get=fake_get)

    with _local_timezone("America/New_York"):  # UTC-5 in January, no DST
        result = bound.runner.invoke(
            hub_group,
            ["analytics", "events", "--since", "2026-01-01T10:00:00", "--until", "2026-01-01T12:00:00"],
        )

    assert result.exit_code == 0, result.output
    assert calls[0]["since"] == "2026-01-01T15:00:00+00:00"
    assert calls[0]["until"] == "2026-01-01T17:00:00+00:00"


# --- the bare 401/403 messages --------------------------------------------------------


def test_a_bare_401_gets_the_login_hint() -> None:
    bound = bind_stubs(get=lambda *a, **k: _FakeResponse(401))

    result = bound.runner.invoke(hub_group, ["analytics", "events"])

    assert result.exit_code != 0
    assert "blizzard hub login" in result.output


def test_a_bare_403_surfaces_the_servers_detail() -> None:
    bound = bind_stubs(get=lambda *a, **k: _FakeResponse(403, {"detail": "missing permission 'transcript:read'"}))

    result = bound.runner.invoke(hub_group, ["analytics", "events"])

    assert result.exit_code != 0
    assert "missing permission 'transcript:read'" in result.output
