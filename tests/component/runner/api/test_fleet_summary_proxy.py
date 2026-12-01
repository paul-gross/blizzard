"""The runner-local fleet-summary pass-through proxy — ``GET /api/fleet-summary``.

Proves the runner's half of the forward: it uses the loop's own bearer credential, a
hub outage surfaces as a distinct error rather than empty counts, and an unwired runner
503s instead of pretending."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import httpx2
from fastapi.testclient import TestClient
from structlog.testing import capture_logs

from blizzard.foundation.clock import SystemClock, SystemMonotonicClock
from blizzard.runner.api.hub_proxy import HubProxies
from blizzard.runner.app import runner_seams
from blizzard.runner.config import RunnerConfig
from blizzard.runner.host_config import BuiltRunner, HaltedRunner
from blizzard.runner.process.internal.linux_process_probe import LinuxProcessProbe
from blizzard.runner.route_paths import runner_prefix
from tests.support.child_launch import CHILDREN
from tests.support.composed_host import open_host
from tests.support.config_inputs import create_runner_app
from tests.support.host_files import host_config_of
from tests.support.runner_client import runner_client, sole_runner_id
from tests.support.runner_fakes import make_store, no_retry_clock

_HUB_URL = "http://hub.local:8421"
_COUNTS: dict[str, object] = {"ready": 4, "running": 3, "waiting": 2, "needs": 1}


def _runner_app(
    tmp_path: Path,
    *,
    hub_url: str | None = _HUB_URL,
    hub_token: str = "",
    hub_proxy_client: httpx2.Client | None = None,
) -> TestClient:
    config = RunnerConfig(root=tmp_path, db_url="sqlite://", hub_url=hub_url or "", hub_token=hub_token)
    return runner_client(create_runner_app(config, hub_proxy_client=hub_proxy_client, hub_retry_clock=no_retry_clock()))


def test_proxy_forwards_the_read_to_the_hub(tmp_path: Path) -> None:
    """The route forwards to the hub's fleet-summary route and returns the counts verbatim."""
    seen: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(str(request.url))
        return httpx2.Response(200, json=_COUNTS)

    client = httpx2.Client(transport=httpx2.MockTransport(handler))
    resp = _runner_app(tmp_path, hub_proxy_client=client).get("/api/fleet-summary")

    assert resp.status_code == 200, resp.text
    assert resp.json() == _COUNTS
    assert seen == [f"{_HUB_URL}/api/fleet/summary"]


def test_proxy_forwards_the_authorization_header_when_a_token_is_configured(tmp_path: Path) -> None:
    """The forward carries the same bearer credential as the loop's own hub client."""
    seen_headers: list[httpx2.Headers] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen_headers.append(request.headers)
        return httpx2.Response(200, json=_COUNTS)

    client = httpx2.Client(transport=httpx2.MockTransport(handler))
    resp = _runner_app(tmp_path, hub_token="proxy-token", hub_proxy_client=client).get("/api/fleet-summary")

    assert resp.status_code == 200, resp.text
    assert seen_headers[0]["Authorization"] == "Bearer proxy-token"


def test_proxy_sends_no_authorization_header_when_no_token_is_configured(tmp_path: Path) -> None:
    """A runner holding no ``hub_token`` sends no ``Authorization`` header at all."""
    seen_headers: list[httpx2.Headers] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen_headers.append(request.headers)
        return httpx2.Response(200, json=_COUNTS)

    client = httpx2.Client(transport=httpx2.MockTransport(handler))
    resp = _runner_app(tmp_path, hub_proxy_client=client).get("/api/fleet-summary")

    assert resp.status_code == 200, resp.text
    assert "Authorization" not in seen_headers[0]


def test_proxy_passes_through_the_hub_status(tmp_path: Path) -> None:
    """A hub 5xx surfaces with the hub's own status — a distinct error, not empty counts."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(500, json={"detail": "hub store error"})

    client = httpx2.Client(transport=httpx2.MockTransport(handler))
    resp = _runner_app(tmp_path, hub_proxy_client=client).get("/api/fleet-summary")

    assert resp.status_code == 500
    assert resp.json()["detail"] == "hub store error"


def test_proxy_502_when_the_hub_is_unreachable(tmp_path: Path) -> None:
    """A transport failure to the hub is a 502 — never a pretend answer of empty counts."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("connection refused")

    client = httpx2.Client(transport=httpx2.MockTransport(handler))
    resp = _runner_app(tmp_path, hub_proxy_client=client).get("/api/fleet-summary")

    assert resp.status_code == 502
    assert "unreachable" in resp.json()["detail"]


def test_proxy_unreachable_hub_line_logs_at_error(tmp_path: Path) -> None:
    """This route's own forward keeps today's ``error`` severity — only the
    dashboard's tolerated fleet-summary call lowers it (``tests/component/runner/api/test_dashboard_route.py``)."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("connection refused")

    client = httpx2.Client(transport=httpx2.MockTransport(handler))
    with capture_logs() as logs:
        resp = _runner_app(tmp_path, hub_proxy_client=client).get("/api/fleet-summary")

    assert resp.status_code == 502
    unreachable = [entry for entry in logs if entry["event"] == "fleet-summary proxy could not reach the hub"]
    assert len(unreachable) == 1
    assert unreachable[0]["log_level"] == "error"


def test_proxy_503_when_the_runner_is_not_wired_to_a_hub(tmp_path: Path) -> None:
    """No ``hub_url`` (never enrolled) 503s before any outbound call."""
    attempted = False

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal attempted
        attempted = True
        return httpx2.Response(200, json=_COUNTS)

    client = httpx2.Client(transport=httpx2.MockTransport(handler))
    resp = _runner_app(tmp_path, hub_url=None, hub_proxy_client=client).get("/api/fleet-summary")

    assert resp.status_code == 503
    assert attempted is False


_UNWIRED = {"detail": "runner not wired to a hub — start via `blizzard runner host`"}


def test_proxy_503_names_the_unwired_hub_on_a_store_less_app(tmp_path: Path) -> None:
    response = _runner_app(tmp_path, hub_url=None).get("/api/fleet-summary")

    assert (response.status_code, response.json()) == (503, _UNWIRED)


def test_an_unknown_halted_or_drained_runner_answers_as_on_any_runner_route(tmp_path: Path) -> None:
    halted = HaltedRunner("broken", "rn_broken", ("failed to start at worker_shell: no shell",))
    app = create_runner_app(
        RunnerConfig(root=tmp_path, db_url="sqlite://", hub_url=_HUB_URL),
        halted=(halted,),
        hub_retry_clock=no_retry_clock(),
    )
    runner_id = sole_runner_id(app)
    with TestClient(app, raise_server_exceptions=False) as client:
        unknown = client.get("/runners/nope/api/fleet-summary")
        stopped = client.get("/runners/rn_broken/api/fleet-summary")
        (child,) = app.state.host_free_runners
        child.close()
        drained = client.get(runner_prefix(runner_id) + "/api/fleet-summary")

    assert (unknown.status_code, unknown.json()) == (404, {"detail": "no runner nope on this host"})
    assert (stopped.status_code, stopped.json()) == (503, {"detail": halted.describe()})
    assert (drained.status_code, drained.json()) == (404, {"detail": f"no runner {runner_id} on this host"})


def test_each_of_two_runners_forwards_to_its_own_hub(tmp_path: Path) -> None:
    seen: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(str(request.url))
        return httpx2.Response(200, json=_COUNTS)

    seams = tuple(
        runner_seams(
            RunnerConfig(root=tmp_path, db_url="sqlite://", runner_id=runner_id, hub_url=hub_url),
            clock=SystemClock(),
            monotonic_clock=SystemMonotonicClock(),
            process=LinuxProcessProbe(),
            children=CHILDREN,
            hub_proxy_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
        )
        for runner_id, hub_url in (("rn_a", "http://hub-a.local"), ("rn_b", "http://hub-b.local"))
    )
    app = create_runner_app(
        RunnerConfig(root=tmp_path, db_url="sqlite://", hub_url=_HUB_URL),
        runners=seams,
        hub_retry_clock=no_retry_clock(),
    )
    with TestClient(app) as client:
        for runner_id in ("rn_b", "rn_a"):
            assert client.get(runner_prefix(runner_id) + "/api/fleet-summary").json() == _COUNTS

    assert seen == ["http://hub-b.local/api/fleet/summary", "http://hub-a.local/api/fleet/summary"]


def test_each_runner_a_host_root_serves_forwards_to_its_own_hub(tmp_path: Path) -> None:
    config = RunnerConfig(root=tmp_path, db_url=f"sqlite:///{tmp_path / 'runner.db'}")
    make_store(config.db_url)
    built = tuple(
        BuiltRunner(runner_id, dataclasses.replace(config, runner_id=runner_id, hub_url=hub_url))
        for runner_id, hub_url in (("rn_a", "http://hub-a.local"), ("rn_b", "http://hub-b.local"))
    )
    opened = open_host(host_config_of(config), built)
    try:
        channels = {
            runner_id: child.resolver.get(HubProxies).named("fleet-summary")
            for runner_id, child in zip(("rn_a", "rn_b"), opened.children, strict=True)
        }
    finally:
        opened.close()

    assert {runner_id: channel.config.hub_url for runner_id, channel in channels.items()} == {
        "rn_a": "http://hub-a.local",
        "rn_b": "http://hub-b.local",
    }
    assert {runner_id: str(channel.client.base_url) for runner_id, channel in channels.items()} == {
        "rn_a": "http://hub-a.local",
        "rn_b": "http://hub-b.local",
    }
