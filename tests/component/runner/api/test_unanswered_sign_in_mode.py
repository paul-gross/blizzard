"""The human lane while the hub has not said whether it has sign-in: closed over the network, open on the socket, and
asked again until the hub answers (component tier)."""

from __future__ import annotations

import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.support.config_inputs import create_runner_app, in_memory_runner_engine
from tests.support.runner_client import runner_client
from tests.support.runner_fakes import (
    ManualMonotonicClock,
    SqlAlchemyRunnerStore,
    registered_identity,
    runner_store_errors,
)
from winter_fleet.runner.auth.hub_auth_mode import IHubAuthMode
from winter_fleet.runner.auth.internal.http_hub_auth_mode import RETRY_SECONDS
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.hub.identity import ICurrentRunnerIdentity
from winter_fleet.wire.auth import IDP_DISABLED

Answer = Callable[[httpx2.Request], httpx2.Response]


def _refused(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ConnectError("connection refused", request=request)


def _timed_out(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ReadTimeout("timed out", request=request)


def _garbled(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.DecodingError("not gzip", request=request)


def _answers(status: int, **content: object) -> Answer:
    return lambda _request: httpx2.Response(status, **content)  # pyright: ignore[reportArgumentType]  # forwarded as is


_SIGN_IN_ON = _answers(200, json={"keys": []})
_SIGN_IN_OFF = _answers(404, json={"type": IDP_DISABLED, "status": 404})

_NO_ANSWER = {
    "refused": _refused,
    "timeout": _timed_out,
    "garbled": _garbled,
    "500": _answers(500),
    "503": _answers(503, json={"detail": "starting"}),
    "503-naming-no-sign-in": _answers(503, json={"type": IDP_DISABLED}),
    "redirect": _answers(302, headers={"location": "http://elsewhere.example/"}),
    "plain-404": _answers(404),
    "json-404": _answers(404, json={"detail": "Not Found"}),
    "list-404": _answers(404, json=[IDP_DISABLED]),
    "page-404": _answers(404, text=f"<html>{IDP_DISABLED}</html>"),
    "undecodable-404": _answers(404, content=b"\xff\xfe{"),
    "other-problem-404": _answers(404, json={"type": "urn:blizzard:problem:tenant-required"}),
    "proxy-page-200": _answers(200, text="<html>sign in to the network</html>"),
    "keyless-200": _answers(200, json={"type": IDP_DISABLED}),
    "empty-204": _answers(204),
}


@dataclass
class _Hub:
    """A hub double whose one answer a test sets, counting how often the runner asked."""

    root: Path
    answer: Answer
    clock: ManualMonotonicClock = field(default_factory=ManualMonotonicClock)
    asked: int = 0

    def __post_init__(self) -> None:
        self.store = SqlAlchemyRunnerStore(in_memory_runner_engine(), runner_store_errors())
        self.app: FastAPI = create_runner_app(
            RunnerConfig(root=self.root, db_url="sqlite://", name="runner-a", hub_url="http://hub.example"),
            store=self.store,
            services={ICurrentRunnerIdentity | None: registered_identity("runner-a", "runner-a")},
            hub_http_client=httpx2.Client(transport=httpx2.MockTransport(self._handle), base_url="http://hub.example"),
            hub_retry_clock=self.clock,
        )

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/api/auth/jwks.json"
        self.asked += 1
        return self.answer(request)

    def network(self) -> TestClient:
        return runner_client(self.app, follow_redirects=False)

    def session(self) -> dict[str, object]:
        return TestClient(self.app).get("/api/auth/session").json()

    def socket(self) -> TestClient:
        return runner_client(self.app, client=None)


@pytest.mark.parametrize("answer", _NO_ANSWER.values(), ids=_NO_ANSWER.keys())
def test_without_the_hubs_answer_the_network_is_refused(tmp_path: Path, answer: Answer) -> None:
    hub = _Hub(tmp_path, answer)
    client = hub.network()

    assert hub.session() == {"auth_enabled": True, "username": None, "superuser": False}
    assert client.get("/api/asks").status_code == 401
    assert client.patch("/api/runner", json={"paused": True}).status_code == 401
    assert client.patch("/api/settings", headers={"If-Match": "1"}, json={"set": {"agents": 9}}).status_code == 401
    page = TestClient(hub.app, follow_redirects=False).get("/")
    assert (page.status_code, page.headers["location"]) == (307, "/api/auth/login?return_to=%2F")


def test_a_hub_that_answers_no_sign_in_opens_the_network_without_a_restart(tmp_path: Path) -> None:
    hub = _Hub(tmp_path, _refused)
    client = hub.network()
    assert client.get("/api/asks").status_code == 401

    hub.answer = _SIGN_IN_OFF
    assert client.get("/api/asks").status_code == 401, "asked again before the retry was due"
    hub.clock.advance(RETRY_SECONDS)
    assert client.get("/api/asks").status_code == 200
    assert hub.session() == {"auth_enabled": False, "username": None, "superuser": True}

    hub.answer = _refused
    hub.clock.advance(RETRY_SECONDS)
    assert client.get("/api/asks").status_code == 200
    assert hub.asked == 2


def test_a_hub_that_answers_sign_in_keeps_the_network_closed_and_is_asked_no_more(tmp_path: Path) -> None:
    hub = _Hub(tmp_path, _refused)
    client = hub.network()
    assert client.get("/api/asks").status_code == 401

    hub.answer = _SIGN_IN_ON
    hub.clock.advance(RETRY_SECONDS)
    assert client.get("/api/asks").status_code == 401

    hub.answer = _SIGN_IN_OFF
    hub.clock.advance(RETRY_SECONDS)
    assert client.get("/api/asks").status_code == 401
    assert hub.asked == 2


def test_a_burst_without_an_answer_asks_the_hub_once(tmp_path: Path) -> None:
    burst = 8
    arrived = threading.Barrier(burst)
    hub = _Hub(tmp_path, _refused)
    auth_mode = hub.app.state.host_resolver.get(IHubAuthMode)

    def ask(_: int) -> bool:
        arrived.wait(timeout=10)
        return auth_mode.enabled()

    with ThreadPoolExecutor(burst) as pool:
        assert list(pool.map(ask, range(burst))) == [True] * burst
    assert hub.asked == 1


def test_a_request_during_the_ask_waits_for_the_hubs_answer(tmp_path: Path) -> None:
    asking, answered = threading.Event(), threading.Event()

    def slow(request: httpx2.Request) -> httpx2.Response:
        asking.set()
        assert answered.wait(timeout=10)
        return _SIGN_IN_OFF(request)

    hub = _Hub(tmp_path, slow)
    auth_mode = hub.app.state.host_resolver.get(IHubAuthMode)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(auth_mode.enabled)
        assert asking.wait(timeout=10)
        second = pool.submit(auth_mode.enabled)
        answered.set()
        assert (first.result(timeout=10), second.result(timeout=10)) == (False, False)
    assert hub.asked == 1


def test_the_socket_is_served_without_the_hubs_answer_and_without_asking(tmp_path: Path) -> None:
    hub = _Hub(tmp_path, _refused)
    assert hub.socket().get("/api/asks").status_code == 200
    assert hub.asked == 0
