"""``blizzard hub events`` — a pure client of ``GET /api/events`` driven with the
client factory stubbed (unit tier): the flag-to-query mapping, the human listing, and ``--json`` passthrough."""

from __future__ import annotations

import contextlib
import json
import os
import time
from collections.abc import Generator
from typing import cast

import pytest

from tests.support.worker_http import Bound, bind_stubs
from winter_fleet.hub.cli import hub as hub_group
from winter_fleet.hub.cli.events import FeedListing
from winter_fleet.wire.events import EventView

_EVENT = {
    "id": 1,
    "recorded_at": "2026-08-12T09:00:00Z",
    "severity": "warning",
    "kind": "attempt-failed",
    "runner_id": "r1",
    "chunk_id": "ch_a",
    "lease_id": "l1",
    "node_name": "build",
    "message": "retried",
    "detail": {"via": "advance"},
}


class _FakeResponse:
    def __init__(self, status_code: int, payload: object) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self) -> object:
        return self._payload

    def raise_for_status(self) -> None:
        pass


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


def _capture(body: object) -> tuple[Bound, list[dict[str, object]]]:
    calls: list[dict[str, object]] = []

    def fake_get(url: str, **kwargs: object) -> _FakeResponse:
        calls.append({"url": url, **kwargs})
        return _FakeResponse(200, body)

    return bind_stubs(get=fake_get), calls


def test_every_flag_maps_onto_its_query_parameter() -> None:
    bound, calls = _capture({"events": []})

    with _local_timezone("America/New_York"):
        result = bound.runner.invoke(
            hub_group,
            [
                "events",
                "--severity",
                "warning",
                "--runner",
                "r1",
                "--chunk",
                "ch_a",
                "--since",
                "2026-08-12T05:00:00",
                "--until",
                "2026-08-12T06:00:00",
                "--kind",
                "attempt-failed",
                "--cursor",
                "abc",
                "--limit",
                "7",
            ],
        )

    assert result.exit_code == 0, result.output
    assert str(calls[0]["url"]).endswith("/api/events")
    params = calls[0]["params"]
    assert isinstance(params, dict)
    assert params["severity"] == "warning"
    assert params["runner_id"] == "r1"
    assert params["chunk_id"] == "ch_a"
    assert isinstance(params["since"], str)
    assert params["since"].startswith("2026-08-12T09:00:00")
    assert params["limit"] == "7"
    assert params["kind"] == "attempt-failed"
    assert params["cursor"] == "abc"
    assert isinstance(params["until"], str)
    assert params["until"].startswith("2026-08-12T10:00:00")


def test_no_flags_sends_no_filters() -> None:
    bound, calls = _capture({"events": []})

    result = bound.runner.invoke(hub_group, ["events"])

    assert result.exit_code == 0, result.output
    assert not calls[0].get("params")
    assert "no events" in result.output


@pytest.mark.parametrize("args", [["--limit", "0"], ["--limit", "1001"], ["--severity", "loud"]])
def test_out_of_range_flags_are_refused_before_the_wire(args: list[str]) -> None:
    bound = bind_stubs(get=lambda *a, **k: pytest.fail("must not reach the hub"))

    result = bound.runner.invoke(hub_group, ["events", *args])

    assert result.exit_code != 0


def test_default_output_is_one_human_line_per_event() -> None:
    bound, _ = _capture({"events": [_EVENT]})

    result = bound.runner.invoke(hub_group, ["events"])

    assert result.exit_code == 0, result.output
    line = result.output.strip()
    assert "attempt-failed" in line
    assert "runner=r1" in line
    assert "chunk=ch_a" in line
    assert "node=build" in line
    assert "retried" in line
    assert "{" not in result.output


def test_json_prints_the_raw_response_including_detail() -> None:
    body = {"events": [_EVENT]}
    bound, _ = _capture(body)

    result = bound.runner.invoke(hub_group, ["events", "--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == body


@pytest.mark.parametrize(
    ("row", "line"),
    [
        (
            {"runner_id": None, "chunk_id": "ch_a", "node_name": "build"},
            "2026-08-12T09:00:00Z  warning  attempt-failed chunk=ch_a node=build  retried",
        ),
        (
            {"runner_id": "r1", "chunk_id": None, "node_name": "build"},
            "2026-08-12T09:00:00Z  warning  attempt-failed runner=r1 node=build  retried",
        ),
        (
            {"runner_id": "r1", "chunk_id": "ch_a", "node_name": None},
            "2026-08-12T09:00:00Z  warning  attempt-failed runner=r1 chunk=ch_a  retried",
        ),
        (
            {"runner_id": "", "chunk_id": "", "node_name": ""},
            "2026-08-12T09:00:00Z  warning  attempt-failed  retried",
        ),
        (
            {},
            "2026-08-12T09:00:00Z  warning  attempt-failed  retried",
        ),
    ],
)
def test_an_event_lacking_runner_chunk_or_node_omits_just_that_token(row: dict[str, object], line: str) -> None:
    sparse = {k: v for k, v in _EVENT.items() if k not in ("runner_id", "chunk_id", "node_name")} | row

    event = EventView.model_validate(sparse)

    assert FeedListing([event]).line(event) == line


def test_an_escalation_row_keeps_its_detail_on_the_text_line() -> None:
    row = EventView.model_validate(
        _EVENT | {"detail": {"cause": "retries-exhausted", "detail": "build failed 3 times"}}
    )

    assert FeedListing([row]).line(row).endswith("retried (build failed 3 times)")


@pytest.mark.parametrize(
    "detail",
    [None, {"detail": ""}, {"detail": 5}, {"other": "x"}],
)
def test_a_detail_that_is_not_an_explanation_adds_nothing_to_the_text_line(detail: object) -> None:
    row = EventView.model_validate(_EVENT | {"detail": detail})

    assert FeedListing([row]).line(row) == (
        "2026-08-12T09:00:00Z  warning  attempt-failed runner=r1 chunk=ch_a node=build  retried"
    )


def test_all_follows_the_cursor_and_prints_every_page_once() -> None:
    pages = [
        {"events": [_EVENT], "next_cursor": "c1"},
        {"events": [{**_EVENT, "id": 2, "message": "older"}]},
    ]
    calls: list[dict[str, object]] = []

    def fake_get(url: str, **kwargs: object) -> _FakeResponse:
        calls.append({**kwargs, "params": dict(cast(dict[str, str], kwargs["params"]))})
        return _FakeResponse(200, pages[len(calls) - 1])

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(hub_group, ["events", "--all", "--kind", "attempt-failed", "--json"])

    assert result.exit_code == 0, result.output
    assert [e["id"] for e in json.loads(result.stdout)] == [1, 2]
    first, second = (c["params"] for c in calls)
    assert isinstance(first, dict) and isinstance(second, dict)
    assert first["limit"] == "1000" and "cursor" not in first
    assert second["cursor"] == "c1" and second["kind"] == "attempt-failed"


def test_one_page_names_the_next_cursor_for_a_human() -> None:
    bound, _ = _capture({"events": [_EVENT], "next_cursor": "c9"})

    result = bound.runner.invoke(hub_group, ["events"])

    assert result.exit_code == 0, result.output
    assert result.output.strip().splitlines()[-1] == "next cursor: c9"


@pytest.mark.parametrize("args", [["--all", "--cursor", "c"], ["--all", "--limit", "5"]])
def test_all_is_incompatible_with_cursor_and_limit(args: list[str]) -> None:
    bound = bind_stubs(get=lambda *a, **k: pytest.fail("must not reach the hub"))

    result = bound.runner.invoke(hub_group, ["events", *args])

    assert result.exit_code == 2
    assert "incompatible" in result.output
