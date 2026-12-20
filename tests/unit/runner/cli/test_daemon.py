from __future__ import annotations

import httpx2
import pytest
from click import ClickException
from pydantic import TypeAdapter

from winter_fleet.runner.cli.daemon import RunnerDaemon


def _daemon(response: httpx2.Response, selector: str | None = None) -> RunnerDaemon:
    client = httpx2.Client(transport=httpx2.MockTransport(lambda _request: response), base_url="http://host")
    return RunnerDaemon("status", client, "socket", selector)


@pytest.mark.parametrize("state", ["halted", "future-state"])
def test_served_runner_is_addressable_regardless_of_state(state: str) -> None:
    with _daemon(
        httpx2.Response(200, json={"items": [{"name": "alpha", "runner_id": "rn_a", "state": state, "served": True}]})
    ) as daemon:
        assert daemon.runner_path("/api/runner") == "/runners/rn_a/api/runner"


def test_unserved_runner_is_not_addressable_even_if_state_is_serving() -> None:
    response = httpx2.Response(
        200,
        json={
            "items": [
                {
                    "name": "alpha",
                    "runner_id": "rn_a",
                    "state": "serving",
                    "served": False,
                    "halted_reasons": ["bad configuration"],
                }
            ]
        },
    )
    with _daemon(response) as daemon, pytest.raises(ClickException, match=r"serves no runner.*bad configuration"):
        daemon.runner_id()


def test_a_runner_not_started_yet_is_named_starting_rather_than_halted() -> None:
    items = [
        {"name": "alpha", "runner_id": "rn_a", "state": "serving", "served": True},
        {"name": "beta", "runner_id": "rn_b", "state": "starting", "served": False},
    ]
    with (
        _daemon(httpx2.Response(200, json={"items": items}), "beta") as daemon,
        pytest.raises(ClickException) as caught,
    ):
        daemon.runner_id()
    assert "holds runner beta (rn_b), which is starting" in str(caught.value)
    assert "halted" not in str(caught.value)


@pytest.mark.parametrize("body", [b'{"items":', b'{"items": [{"name": "secret"}]}'])
def test_bad_runner_list_is_redacted(body: bytes) -> None:
    answer = httpx2.Response(200, content=body, request=httpx2.Request("GET", "http://host/api/host/runners"))
    with _daemon(answer) as daemon, pytest.raises(ClickException) as caught:
        daemon.runner_id()
    assert "GET /host/runners: unreadable answer from the runner at socket" in str(caught.value)
    assert "secret" not in str(caught.value)


@pytest.mark.parametrize(
    "where,expected",
    [("/tmp/runner.sock", "/tmp/runner.sock"), ("http://user:secret@host:8431/path?token=secret", "http://host:8431")],
)
def test_decode_answer_names_safe_host_address(where: str, expected: str) -> None:
    client = httpx2.Client()
    with RunnerDaemon("traces replay", client, where) as daemon, pytest.raises(ClickException) as caught:
        answer = httpx2.Response(
            200, content=b'{"secret":', request=httpx2.Request("POST", "http://host/runners/rn_1/api/traces/replay")
        )
        daemon.decode_answer(answer, TypeAdapter(dict[str, str]))
    assert f"POST /runners/rn_1/api/traces/replay: unreadable answer from the runner at {expected}" in str(caught.value)
    assert "secret" not in str(caught.value)


def test_ambiguity_names_unknown_state_and_runner_ids() -> None:
    response = httpx2.Response(
        200,
        json={
            "items": [
                {"name": "alpha", "runner_id": "rn_a", "state": "future-state", "served": True},
                {"name": "beta", "runner_id": "rn_b", "state": "serving", "served": True},
            ]
        },
    )
    with _daemon(response) as daemon, pytest.raises(ClickException) as caught:
        daemon.runner_id()
    assert "alpha (rn_a, future-state), beta (rn_b, serving)" in str(caught.value)
