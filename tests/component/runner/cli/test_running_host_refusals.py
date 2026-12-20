"""The verbs that reach a running host only over its socket: each shows a refusal as its own lead-in followed by the
shared words — the host's message, each failing setting, and the type."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx2
import pytest

from tests.support.config_inputs import load_host_config
from tests.support.runner_add_retire import (
    _registered,  # pyright: ignore[reportPrivateUsage]
)
from tests.support.runner_init_fakes import FakeInitHub
from tests.support.worker_http import bind_transport
from winter_fleet.cli.main import blizzard

_TYPE = "urn:blizzard:problem:unknown-here"
_ERRORS = [{"key": "agents", "why": "too many"}]
_REFUSAL: dict[str, Any] = {"detail": "the host's reason", "errors": _ERRORS, "type": _TYPE}
_WORDS = f"the host's reason: {json.dumps(_ERRORS)} ({_TYPE})"

_READS: dict[str, dict[str, Any]] = {
    "/api/health": {},
    "/api/host/workspaces": {"items": [{"workspace_id": "workspace-local", "max_environments": 1}]},
    "/api/host/subscriptions": {"items": []},
    "/api/host/runners": {"items": [{"name": "r-one", "runner_id": "rn_1", "state": "serving", "served": True}]},
}

_VERBS = [
    (("add", "r2", "--project", "default"), "did not add runner r2: "),
    (("retire", "--runner", "r-one"), "did not retire runner r-one: "),
    (("workspace", "get", "ws-b"), "did not read workspace ws-b: "),
    (("token", "set", "--runner", "r-one"), "the host refused runner r-one's token: "),
]


def _refused(root: Path, refusal: httpx2.Response, *argv: str) -> str:
    """The output of ``argv`` against a running host whose own reads answer and which otherwise gives ``refusal``."""

    def answer(request: httpx2.Request) -> httpx2.Response:
        if request.method == "GET" and request.url.path in _READS:
            return httpx2.Response(200, json=_READS[request.url.path])
        return refusal

    socket_path = load_host_config(root).layout.socket_path
    socket_path.parent.mkdir(parents=True, exist_ok=True)
    socket_path.touch()
    bound = bind_transport(answer)
    result = bound.runner.invoke(blizzard, ["runner", *argv, "--dir", str(root)], input="tok-new\\n")
    assert result.exit_code == 1, result.output
    return result.output


@pytest.mark.parametrize(("argv", "lead_in"), _VERBS)
def test_a_refusal_follows_the_verbs_lead_in_with_the_shared_words(
    tmp_path: Path, fake_init_hub: FakeInitHub, argv: tuple[str, ...], lead_in: str
) -> None:
    root = _registered(tmp_path, fake_init_hub)

    output = _refused(root, httpx2.Response(422, json=_REFUSAL), *argv)

    assert f"{lead_in}{_WORDS}\n" in output


@pytest.mark.parametrize(("argv", "lead_in"), _VERBS)
def test_a_refusal_with_no_message_names_the_http_status(
    tmp_path: Path, fake_init_hub: FakeInitHub, argv: tuple[str, ...], lead_in: str
) -> None:
    root = _registered(tmp_path, fake_init_hub)

    output = _refused(root, httpx2.Response(403), *argv)

    assert f"{lead_in}HTTP 403 Forbidden\n" in output
