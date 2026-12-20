"""The runner-local chunk-detail pass-through proxy — route + forward shape.

Proves the *runner's* half of pause/resume: the runner route over a real app, the hub
reached through a stubbed ``httpx2.Client``, and the 202/404/409 + 502-on-unreachable
pass-through. The hub half (the domain refusal, the pause fact) is ``tests/component/hub/api/test_chunks.py``'s.
"""

from __future__ import annotations

from pathlib import Path

import httpx2
import pytest
from fastapi.testclient import TestClient

from tests.support.config_inputs import create_runner_app
from tests.support.runner_client import runner_client, sole_runner_id
from tests.support.runner_fakes import no_retry_clock
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.hosting.model import HaltedRunner
from winter_fleet.runner.route_paths import runner_prefix

_HUB_URL = "http://hub.local:8421"
_CHUNK = "ch_pass"
_DETAIL: dict[str, object] = {
    "chunk_id": _CHUNK,
    "graph_id": "gr_1",
    "status": "running",
    "current_node_id": "nd_build",
    "current_node_name": "build",
    "latest_epoch": 1,
    "work_refs": [{"source": "widget", "ref": "42", "label": "widget#42", "web_url": "http://forge.local/42"}],
    "pause": None,
    "history": [
        {
            "from_node_id": "nd_plan",
            "from_node_name": "plan",
            "to_node_id": "nd_build",
            "to_node_name": "build",
            "choice_name": "acceptable",
            "epoch": 1,
            "recorded_at": "2026-08-16T00:00:00Z",
        }
    ],
    "artifacts": [
        {
            "key": "build.retrospective.1",
            "kind": "asset",
            "name": "retrospective",
            "node_id": "nd_build",
            "node_name": "build",
            "epoch": 1,
            "content": "went fine",
        }
    ],
    "escalation": {"epoch": 1, "takeover_command": "winter runner takeover ch_pass"},
}
_SUMMARY: dict[str, object] = {
    "chunk_id": _CHUNK,
    "graph_id": "gr_1",
    "status": "waiting_on_human",
    "current_node_id": "nd_build",
    "current_node_name": "build",
    "runner_id": None,
    "environment_count": 0,
}


def _runner_app(tmp_path: Path, *, hub_proxy_client: httpx2.Client | None = None) -> TestClient:
    config = RunnerConfig(root=tmp_path, db_url="sqlite://", hub_url=_HUB_URL)
    return runner_client(create_runner_app(config, hub_proxy_client=hub_proxy_client, hub_retry_clock=no_retry_clock()))


def test_get_chunk_forwards_to_the_fleet_route(tmp_path: Path) -> None:
    seen: list[tuple[str, str]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append((request.method, str(request.url)))
        return httpx2.Response(200, json=_DETAIL)

    client = httpx2.Client(transport=httpx2.MockTransport(handler))
    resp = _runner_app(tmp_path, hub_proxy_client=client).get(f"/api/chunks/{_CHUNK}")

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["chunk_id"] == _CHUNK
    assert body["work_refs"][0]["web_url"] == "http://forge.local/42"
    assert body["history"][0]["to_node_name"] == "build"
    assert body["artifacts"][0]["content"] == "went fine"
    assert body["escalation"]["takeover_command"] == "winter runner takeover ch_pass"
    assert seen == [("GET", f"{_HUB_URL}/api/fleet/chunks/{_CHUNK}")]


def test_get_chunk_anchors_only_the_hub_board_pointer(tmp_path: Path) -> None:
    refs = [
        {"source": "hub", "ref": "1", "web_url": "/board/chunk/ch_holder"},
        {"source": "forge", "ref": "2", "web_url": "https://forge.example/issues/2"},
        {"source": "forge", "ref": "3", "web_url": "/board/chunk/ch_other"},
        {"source": "hub", "ref": "4", "web_url": "https://hub.example/board/chunk/ch_4"},
        {"source": "hub", "ref": "5", "web_url": "//evil.example/board/chunk/ch_5"},
    ]
    client = httpx2.Client(
        transport=httpx2.MockTransport(lambda _: httpx2.Response(200, json={**_DETAIL, "work_refs": refs}))
    )
    response = _runner_app(tmp_path, hub_proxy_client=client).get(f"/api/chunks/{_CHUNK}")
    assert response.status_code == 200
    assert [ref["web_url"] for ref in response.json()["work_refs"]] == [
        f"{_HUB_URL}/board/chunk/ch_holder",
        "https://forge.example/issues/2",
        "/board/chunk/ch_other",
        "https://hub.example/board/chunk/ch_4",
        "//evil.example/board/chunk/ch_5",
    ]


def test_get_chunk_passes_through_a_hub_404(tmp_path: Path) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(404, json={"detail": "unknown chunk ch_pass"})

    client = httpx2.Client(transport=httpx2.MockTransport(handler))
    resp = _runner_app(tmp_path, hub_proxy_client=client).get(f"/api/chunks/{_CHUNK}")

    assert resp.status_code == 404
    assert resp.json()["detail"] == "unknown chunk ch_pass"


def test_get_chunk_502_when_the_hub_is_unreachable(tmp_path: Path) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("connection refused")

    client = httpx2.Client(transport=httpx2.MockTransport(handler))
    resp = _runner_app(tmp_path, hub_proxy_client=client).get(f"/api/chunks/{_CHUNK}")

    assert resp.status_code == 502
    assert "unreachable" in resp.json()["detail"]


@pytest.mark.parametrize("verb", ["pause", "resume"])
def test_pause_and_resume_forward_to_the_fleet_route(tmp_path: Path, verb: str) -> None:
    seen: list[tuple[str, str]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append((request.method, str(request.url)))
        return httpx2.Response(202, json=_SUMMARY)

    client = httpx2.Client(transport=httpx2.MockTransport(handler))
    resp = _runner_app(tmp_path, hub_proxy_client=client).post(f"/api/chunks/{_CHUNK}/{verb}")

    assert resp.status_code == 202, resp.text
    assert resp.json()["chunk_id"] == _CHUNK
    assert seen == [("POST", f"{_HUB_URL}/api/fleet/chunks/{_CHUNK}/{verb}")]


def test_pause_passes_through_a_hub_409(tmp_path: Path) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(409, json={"detail": "chunk ch_pass is not pausable"})

    client = httpx2.Client(transport=httpx2.MockTransport(handler))
    resp = _runner_app(tmp_path, hub_proxy_client=client).post(f"/api/chunks/{_CHUNK}/pause")

    assert resp.status_code == 409
    assert resp.json()["detail"] == "chunk ch_pass is not pausable"


def test_proxy_forwards_the_authorization_header_when_a_token_is_configured(tmp_path: Path) -> None:
    seen_headers: list[httpx2.Headers] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen_headers.append(request.headers)
        return httpx2.Response(200, json=_DETAIL)

    client = httpx2.Client(transport=httpx2.MockTransport(handler))
    config = RunnerConfig(root=tmp_path, db_url="sqlite://", hub_url=_HUB_URL, hub_token="proxy-token")
    resp = runner_client(create_runner_app(config, hub_proxy_client=client)).get(f"/api/chunks/{_CHUNK}")

    assert resp.status_code == 200, resp.text
    assert seen_headers[0]["Authorization"] == "Bearer proxy-token"


def test_503_when_the_runner_is_not_wired_to_a_hub(tmp_path: Path) -> None:
    config = RunnerConfig(root=tmp_path, db_url="sqlite://", hub_url="")
    resp = runner_client(create_runner_app(config)).get(f"/api/chunks/{_CHUNK}")

    assert resp.status_code == 503


_ROUTES = [
    ("GET", f"/api/chunks/{_CHUNK}"),
    ("POST", f"/api/chunks/{_CHUNK}/pause"),
    ("POST", f"/api/chunks/{_CHUNK}/resume"),
]


@pytest.mark.parametrize(("method", "path"), _ROUTES)
def test_each_route_503s_naming_the_unwired_hub_before_any_forward(tmp_path: Path, method: str, path: str) -> None:
    attempted: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        attempted.append(str(request.url))
        return httpx2.Response(200, json=_DETAIL)

    config = RunnerConfig(root=tmp_path, db_url="sqlite://", hub_url="")
    client = httpx2.Client(transport=httpx2.MockTransport(handler))
    response = runner_client(create_runner_app(config, hub_proxy_client=client)).request(method, path)

    assert (response.status_code, response.json()) == (
        503,
        {"detail": "runner not wired to a hub — start via `winter-fleet runner host`"},
    )
    assert attempted == []


@pytest.mark.parametrize(("method", "path"), _ROUTES)
def test_an_unknown_halted_or_drained_runner_answers_as_on_any_runner_route(
    tmp_path: Path, method: str, path: str
) -> None:
    halted = HaltedRunner("broken", "rn_broken", ("failed to start at worker_shell: no shell",))
    app = create_runner_app(
        RunnerConfig(root=tmp_path, db_url="sqlite://", hub_url=_HUB_URL),
        halted=(halted,),
        hub_retry_clock=no_retry_clock(),
    )
    runner_id = sole_runner_id(app)
    with TestClient(app, raise_server_exceptions=False) as client:
        unknown = client.request(method, "/runners/nope" + path)
        stopped = client.request(method, "/runners/rn_broken" + path)
        (child,) = app.state.host_free_runners
        child.close()
        drained = client.request(method, runner_prefix(runner_id) + path)

    assert (unknown.status_code, unknown.json()) == (404, {"detail": "no runner nope on this host"})
    assert (stopped.status_code, stopped.json()) == (503, {"detail": halted.describe()})
    assert (drained.status_code, drained.json()) == (404, {"detail": f"no runner {runner_id} on this host"})
