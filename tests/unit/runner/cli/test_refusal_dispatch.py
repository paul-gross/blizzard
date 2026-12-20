"""How the runner verbs end a refusal or a failed connection (unit tier): a refusal a verb knows by its problem
``type`` takes the verb's own wording and any other the shared one; no diagnostic shows a URL's credentials; and a
takeover ended elsewhere keeps its session's exit code."""

from __future__ import annotations

import base64
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx2
import pytest
from click.testing import CliRunner, Result

from tests.support.worker_http import bind_transport
from winter_fleet.runner.cli import runner as runner_group
from winter_fleet.runner.cli.children import RunnerCliCollaborators
from winter_fleet.runner.process.child_env import ChildEnv
from winter_fleet.runner.process.child_processes import ShellCommand
from winter_fleet.runner.process.internal.subprocess_child_processes import SubprocessChildProcesses
from winter_fleet.wire.requeue import CHUNK_NOT_REQUEUEABLE, REQUEUE_BLOCKED_BY_TAKEOVER
from winter_fleet.wire.runner_selftest import UNKNOWN_HARNESS
from winter_fleet.wire.takeover import (
    CHUNK_NOT_TAKEABLE,
    LIVE_WORKER_CONFLICT,
    SUBMISSION_PENDING,
    TAKEOVER_ENDED,
    TAKEOVER_NOT_FOUND,
    TAKEOVER_OWNER_UNAVAILABLE,
)

_URL = "http://runner.local:8500"
_UNKNOWN = "urn:blizzard:problem:unknown-here"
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


def test_a_refusal_with_no_message_names_the_http_status() -> None:
    result = _invoke(httpx2.Response(409), "requeue", "ch_1")

    assert result.exit_code == 1, result.output
    assert result.output == "Error: requeue: HTTP 409 Conflict\n"


@pytest.mark.parametrize("verb", ["status", "pause"])
def test_a_refusal_of_a_raising_verb_shows_the_runners_reason_and_type(verb: str) -> None:
    result = _invoke(httpx2.Response(403, json=_body(_UNKNOWN)), verb)

    assert result.exit_code == 1, result.output
    assert result.output == f"Error: {verb}: the runner's reason ({_UNKNOWN})\n"


def test_settings_names_the_http_status_of_a_refusal_with_no_message() -> None:
    result = _invoke(httpx2.Response(403), "settings", "get")

    assert result.exit_code == 1, result.output
    assert result.output == "Error: settings get: HTTP 403 Forbidden\n"


def test_settings_shows_the_message_then_each_failing_setting_then_the_type() -> None:
    body = {**_body(_UNKNOWN), "errors": [{"key": "agents", "why": "too many"}]}

    result = _invoke(httpx2.Response(422, json=body), "settings", "get")

    assert result.exit_code == 1, result.output
    assert result.output == (f"Error: settings get: the runner's reason: {json.dumps(body['errors'])} ({_UNKNOWN})\n")


@pytest.mark.parametrize("url", ["http://user:sekret@runner.local:8500", "HTTP://user:sekret@runner.local:8500"])
def test_a_connection_failure_prints_no_password(url: str) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("no route to http://user:sekret@runner.local:8500/api/host/runners")

    result = bind_transport(handler).runner.invoke(runner_group, ["status", "--runner-url", url])

    assert result.exit_code == 1, result.output
    assert "could not reach the runner at " in result.output
    assert "no route to http://runner.local:8500/api/host/runners" in result.output
    assert "sekret" not in result.output


@pytest.mark.parametrize(
    "url", ["http://user:sekret@runner.local:notaport", "http://user:sekret@[::1", "http://user:se/kret@runner.local:1"]
)
def test_an_unparseable_url_is_refused_without_any_of_it(url: str) -> None:
    result = CliRunner().invoke(runner_group, ["status", "--runner-url", url])

    assert result.exit_code == 1, result.output
    assert result.output == "Error: status: the runner URL is not a valid URL\n"


@pytest.mark.parametrize(
    "url", ["SeCrEt:@runner.local:8500", "user:sekret@runner.local:8500", "ftp://user:sekret@runner.local:21"]
)
def test_a_url_of_another_scheme_is_refused_before_any_request_without_any_of_it(url: str) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise AssertionError("no request is made")

    result = bind_transport(handler).runner.invoke(runner_group, ["status", "--runner-url", url])

    assert result.exit_code == 1, result.output
    assert result.output == "Error: status: the runner URL must start with http:// or https://\n"
    assert "sekret" not in result.output.lower()
    assert "secret" not in result.output.lower()


@pytest.mark.parametrize(
    "url",
    [
        "http://user:12#sekret@runner.local:1",
        "http://user:12?sekret@runner.local:1",
        "http://sekret/en+9==@runner.local:1",
    ],
)
def test_a_password_that_parses_as_the_host_is_not_printed_as_one(url: str) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused")

    result = bind_transport(handler).runner.invoke(runner_group, ["status", "--runner-url", url])

    assert result.exit_code == 1, result.output
    assert result.output == "Error: status: could not reach the runner at http://runner.local:1 (refused)\n"


def test_a_credentialed_url_authenticates_while_diagnostics_name_only_the_address() -> None:
    sent: list[str | None] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(request.headers.get("authorization"))
        return httpx2.Response(200, json=_RUNNERS)

    result = bind_transport(handler).runner.invoke(
        runner_group, ["pause", "--runner", "nope", "--runner-url", "http://user:sekret@runner.local:8500"]
    )

    assert result.exit_code == 1, result.output
    assert f"the host at {_URL} holds no runner 'nope'" in result.output
    assert "sekret" not in result.output
    assert sent == [f"Basic {base64.b64encode(b'user:sekret').decode()}"]


class _Session(SubprocessChildProcesses):
    """A takeover session that exits ``code`` without launching anything."""

    def __init__(self, code: int) -> None:
        self._code = code

    def run_foreground(self, command: ShellCommand, *, cwd: Path | str, env: ChildEnv) -> int:
        return self._code


def _take_over(close: httpx2.Response, *, session_exit: int) -> Result:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/api/host/runners":
            return httpx2.Response(200, json=_RUNNERS)
        if request.method == "POST":
            return httpx2.Response(200, json={"takeover_id": "tko_1", "command": "resume", "workdir": "/ws/e1"})
        return close

    bound = bind_transport(handler)
    carrier = replace(RunnerCliCollaborators.extending(bound.collaborators), children=_Session(session_exit))
    return bound.runner.invoke(runner_group, ["takeover", "ch_1", "--runner-url", _URL], obj=carrier)


def test_a_session_whose_takeover_was_ended_elsewhere_keeps_its_exit_code() -> None:
    result = _take_over(httpx2.Response(404, json=_body(TAKEOVER_ENDED)), session_exit=3)

    assert result.exit_code == 3, result.output
    assert "Error" not in result.output


def test_any_other_refusal_closing_a_sessions_takeover_is_reported() -> None:
    result = _take_over(httpx2.Response(403, json=_body(_UNKNOWN)), session_exit=0)

    assert result.exit_code == 1, result.output
    assert f"Error: takeover: the runner's reason ({_UNKNOWN})" in result.output
