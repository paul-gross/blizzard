"""``blizzard hub runner add|list|get`` — the rendering half with the client stubbed (unit
tier), and the CLI driven against a real hub app (component tier), every by-id verb included."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx2
import pytest

from tests.support.hub_cli_runner import ENV, HUB_URL
from tests.support.worker_http import Bound, bind_stubs
from winter_fleet.hub.cli import hub as hub_group
from winter_fleet.wire.runner import RunnerRegistryView

_ADDED = {"runner_id": "rn_01JC4Z8Q3XKQ1V5W2M7N9P0R6T", "runner_name": "r-claude", "token": "sekrit-token"}


def _respond(status_code: int, payload: object) -> httpx2.Response:
    return httpx2.Response(status_code, json=payload, request=httpx2.Request("GET", HUB_URL))


def _recording(calls: list[dict[str, Any]], response: httpx2.Response) -> Callable[..., httpx2.Response]:
    def fake(url: str, **kwargs: Any) -> httpx2.Response:
        calls.append({"url": url, **kwargs})
        return response

    return fake


def _stub(verb: str, response: httpx2.Response) -> tuple[Bound, list[dict[str, Any]]]:
    calls: list[dict[str, Any]] = []
    return bind_stubs(**{verb: _recording(calls, response)}), calls


def _row(runner_id: str, name: str, **fields: Any) -> dict[str, Any]:
    return {
        "runner_id": runner_id,
        "runner_name": name,
        "connection": "online",
        "online": True,
        "added_at": "2026-10-06T00:00:00Z",
        "added_by": "ada",
        "workspace_id": "w1",
        "hub_paused": False,
        "locally_paused": False,
        **fields,
    }


_NEVER_CONNECTED = {"connection": "never_connected", "online": False, "workspace_id": None, "registered_at": None}


def test_add_posts_the_name_and_prints_the_id_and_the_token_once() -> None:
    bound, calls = _stub("post", _respond(201, _ADDED))

    result = bound.runner.invoke(hub_group, ["runner", "add", "r-claude"], env=ENV)

    assert result.exit_code == 0, result.output
    assert calls[0]["url"] == f"{HUB_URL}/api/runners"
    assert calls[0]["json"] == {"name": "r-claude"}
    assert f"added runner {_ADDED['runner_id']} (r-claude) — never connected" in result.output
    assert "sekrit-token" in result.output.splitlines()
    assert result.output.count("sekrit-token") == 1


@pytest.mark.parametrize("name", ["r-claude", "Mixed.Case 9"])
def test_add_names_only_the_token_set_verb(name: str) -> None:
    bound, _ = _stub("post", _respond(201, {**_ADDED, "runner_name": name}))

    result = bound.runner.invoke(hub_group, ["runner", "add", name], env=ENV)

    assert result.exit_code == 0, result.output
    assert f"`winter runner token set --runner {name}`" in result.output
    assert "BZ_HUB_TOKEN" not in result.output
    assert ".env" not in result.output


def test_enroll_names_only_the_token_set_verb_by_the_runners_id() -> None:
    runner_id = str(_ADDED["runner_id"])
    posted: list[dict[str, Any]] = []
    bound = bind_stubs(post=_recording(posted, _respond(201, {"runner_id": runner_id, "token": "rotated"})))

    result = bound.runner.invoke(hub_group, ["runner", "enroll", runner_id], env=ENV)

    assert result.exit_code == 0, result.output
    assert posted[0]["url"] == f"{HUB_URL}/api/runners/{runner_id}/enrollments"
    # The host's [[runner]] may carry another name after a rename; its id is the one it always declares.
    assert f"`winter runner token set --runner {runner_id}`" in result.output
    assert "rotated" in result.output.splitlines()
    assert "BZ_HUB_TOKEN" not in result.output
    assert ".env" not in result.output


def test_add_under_json_prints_the_raw_body() -> None:
    bound, _ = _stub("post", _respond(201, _ADDED))

    result = bound.runner.invoke(hub_group, ["runner", "add", "r-claude", "--json"], env=ENV)

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == _ADDED


@pytest.mark.parametrize(("status_code", "detail"), [(404, "Not Found"), (405, "Method Not Allowed")])
def test_add_against_a_hub_without_the_add_route_says_the_hub_predates_it(status_code: int, detail: str) -> None:
    bound, _ = _stub("post", _respond(status_code, {"detail": detail}))

    result = bound.runner.invoke(hub_group, ["runner", "add", "r-claude"], env=ENV)

    assert result.exit_code != 0
    assert f"this hub ({HUB_URL}) predates `hub runner add`" in result.output


def test_list_shows_each_runner_s_id_beside_its_name_and_a_never_connected_one_as_such() -> None:
    rows = [
        _row("rn_01JC4Z8Q3XKQ1V5W2M7N9P0R6A", "twin"),
        _row("rn_01JC4Z8Q3XKQ1V5W2M7N9P0R6B", "twin", **_NEVER_CONNECTED),
    ]
    bound, _ = _stub("get", _respond(200, {"runners": rows}))

    result = bound.runner.invoke(hub_group, ["runner", "list"], env=ENV)

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        "rn_01JC4Z8Q3XKQ1V5W2M7N9P0R6A  twin             online          ws=w1",
        "rn_01JC4Z8Q3XKQ1V5W2M7N9P0R6B  twin             never-connected ws=-",
    ]


def test_list_widens_the_name_column_to_the_longest_name_so_the_state_column_lines_up() -> None:
    rows = [
        _row("rn_01JC4Z8Q3XKQ1V5W2M7N9P0R6A", "a-name-past-sixteen-chars"),
        _row("rn_01JC4Z8Q3XKQ1V5W2M7N9P0R6B", "twin", **_NEVER_CONNECTED),
    ]
    bound, _ = _stub("get", _respond(200, {"runners": rows}))

    result = bound.runner.invoke(hub_group, ["runner", "list"], env=ENV)

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        "rn_01JC4Z8Q3XKQ1V5W2M7N9P0R6A  a-name-past-sixteen-chars online          ws=w1",
        "rn_01JC4Z8Q3XKQ1V5W2M7N9P0R6B  twin                      never-connected ws=-",
    ]


def test_show_of_a_never_connected_runner_renders_no_missing_field_as_none() -> None:
    bound, _ = _stub("get", _respond(200, _row("rn_01JC4Z8Q3XKQ1V5W2M7N9P0R6B", "r-claude", **_NEVER_CONNECTED)))

    result = bound.runner.invoke(hub_group, ["runner", "get", "rn_01JC4Z8Q3XKQ1V5W2M7N9P0R6B"], env=ENV)

    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[:2] == [
        "rn_01JC4Z8Q3XKQ1V5W2M7N9P0R6B  r-claude  never-connected  ws=-",
        "  added=2026-10-06T00:00:00Z by ada",
    ]
    assert "None" not in result.output


def _detail(body: dict[str, Any]) -> list[str]:
    from winter_fleet.hub.cli.runner import RunnerDetail

    view = RunnerRegistryView.model_validate(body)
    return list(RunnerDetail(view).lines())


def test_an_active_runner_detail_renders_three_exact_lines() -> None:
    body = {
        "runner_id": "rn_1",
        "runner_name": "xps",
        "connection": "online",
        "online": True,
        "workspace_id": "ws_1",
        "added_at": "2026-09-01T00:00:00Z",
        "added_by": "op",
        "hub_paused": False,
        "locally_paused": True,
    }

    assert _detail(body) == [
        "rn_1  xps  online  ws=ws_1",
        "  added=2026-09-01T00:00:00Z by op",
        "  hub_paused=False  locally_paused=True",
    ]


def test_a_sparse_runner_detail_falls_back_to_dashes() -> None:
    body = {
        "runner_id": "rn_1",
        "runner_name": "",
        "connection": "online",
        "online": False,
        "added_at": "",
        "hub_paused": False,
    }

    assert _detail(body) == [
        "rn_1  -  offline  ws=-",
        "  added=- by -",
        "  hub_paused=False  locally_paused=False",
    ]


def test_a_retired_runner_detail_adds_its_retirement_line() -> None:
    body = {
        "runner_id": "rn_1",
        "runner_name": "xps",
        "connection": "never_connected",
        "online": False,
        "added_at": "2026-09-01T00:00:00Z",
        "hub_paused": False,
        "retired": True,
        "retired_at": "2026-10-01T00:00:00Z",
        "retired_by": "op",
    }

    assert _detail(body) == [
        "rn_1  xps  never-connected  ws=-",
        "  added=2026-09-01T00:00:00Z by -",
        "  hub_paused=False  locally_paused=False",
        "  retired=2026-10-01T00:00:00Z by op",
    ]
