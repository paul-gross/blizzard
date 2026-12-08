"""The control and status routes over their declared services: two runners on one app each answering its own state
while sharing the host's, each absent service refused by its own name in the order the route takes it, and a runner
the host does not serve refused before any service resolves."""

from __future__ import annotations

import dataclasses
from collections.abc import Generator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from blizzard.foundation.clock import FixedClock
from blizzard.runner.api.app_roles import HubProxyClient
from blizzard.runner.config import RunnerConfig
from blizzard.runner.harness.harness_set import HarnessAssemblyKey, HarnessSets
from blizzard.runner.harness.health import HarnessHealthResult
from blizzard.runner.harness.health_cache import HarnessHealthCache, IReadHarnessHealth
from blizzard.runner.harness.registry import HarnessRegistry, IHarnessKnownRegistry, IHarnessSelfTestRegistry
from blizzard.runner.host_layout import HostLayout
from blizzard.runner.hosting.model import HaltedRunner
from blizzard.runner.lifecycle.takeover import TakeoverService
from blizzard.runner.operator.requeue import RequeueService
from blizzard.runner.route_paths import runner_prefix
from blizzard.runner.status.view import RunnerStatusService
from blizzard.runner.stores import IRunnerBinding
from blizzard.runner.throttle.usage_limits import FloorClear
from blizzard.wire.runner_selftest import UNKNOWN_HARNESS
from tests.support.config_inputs import create_runner_app
from tests.support.host_files import one_workspace
from tests.support.runner_client import runner_client
from tests.support.runner_fakes import (
    FIXTURE_RUNNER_ID,
    FakeProvider,
    SqlAlchemyRunnerStore,
    make_store,
    migrated_store_at,
    no_retry_clock,
    registered_identity,
    single_workspace,
)
from tests.support.standalone import standalone_child
from tests.support.status_settings import fixed_status_settings

_NOW = datetime(2026, 7, 19, 12, 0, 0, tzinfo=UTC)
_RUNNERS = ("rn_a", "rn_b")


def _status(store: SqlAlchemyRunnerStore, config: RunnerConfig) -> RunnerStatusService:
    return RunnerStatusService(
        FixedClock(_NOW),
        pause=store,
        daemon_liveness=store,
        lease_record=store,
        outbound=store,
        environments=store,
        asks=store,
        takeover=store,
        escalations=store,
        identity=registered_identity(config.served_id(), config.name),
        identity_verdict=None,
        runner_name=config.name,
        home_workspace=lambda: config.home_workspace.id,
        settings=fixed_status_settings(bindings=(), agents=config.agents, gates=()),
        hub_url=config.hub_url,
        workspaces=single_workspace(FakeProvider({}), workspace_id="ws-1"),
        runner_dir="",
        harnesses=HarnessRegistry({}),
    )


class _NoHealth:
    """A harness health cache holding no reading."""

    def get(self, harness_id: str) -> None:
        return None

    def displayed_version(self, harness_id: str) -> None:
        return None

    def admitted_range(self, harness_id: str) -> None:
        return None


class _Served:
    def __init__(self, client: TestClient, forwarded: list[str], stores: dict[str, SqlAlchemyRunnerStore]) -> None:
        self.client = client
        self.forwarded = forwarded
        self.stores = stores

    def request(self, method: str, runner_id: str, path: str, **kwargs: Any) -> httpx2.Response:
        return self.client.request(method, runner_prefix(runner_id) + "/api" + path, **kwargs)


@pytest.fixture
def served(tmp_path: Path) -> Generator[_Served]:
    """An app serving two runners over one database, each with its own hub, beside one host store."""
    db_url = f"sqlite:///{tmp_path / 'runner.db'}"
    forwarded: list[str] = []

    def hub(request: httpx2.Request) -> httpx2.Response:
        forwarded.append(str(request.url))
        return httpx2.Response(404, json={"detail": "no fleet"})

    clock = FixedClock(_NOW)
    configs: list[RunnerConfig] = []
    stores: dict[str, SqlAlchemyRunnerStore] = {}
    for runner_id in _RUNNERS:
        config = RunnerConfig(
            root=tmp_path,
            db_url=db_url,
            runner_id=runner_id,
            name=f"name-{runner_id}",
            hub_url=f"http://{runner_id}.local",
            workspaces=one_workspace(id="ws-1"),
        )
        stores[runner_id] = make_store(db_url, runner_id)
        configs.append(config)
    app = create_runner_app(
        RunnerConfig(root=tmp_path, db_url=db_url, hub_url="http://hub.local"),
        runners=tuple(configs),
        hub_retry_clock=no_retry_clock(),
        clock=clock,
        engine=stores[_RUNNERS[0]].engine,
        services={IReadHarnessHealth: _NoHealth()},
        runner_services={
            RunnerStatusService | None: {each.served_id(): _status(stores[each.served_id()], each) for each in configs},
            HubProxyClient | None: {
                each.served_id(): HubProxyClient(httpx2.Client(transport=httpx2.MockTransport(hub))) for each in configs
            },
        },
    )
    with TestClient(app) as client:
        yield _Served(client, forwarded, stores)


@pytest.mark.parametrize(("runner_id", "other"), [_RUNNERS, _RUNNERS[::-1]])
def test_one_runners_pause_and_floor_clear_are_its_own(served: _Served, runner_id: str, other: str) -> None:
    paused = served.request("PATCH", runner_id, "/runner", json={"paused": True, "by": "op"})
    cleared = served.request("POST", runner_id, "/runner/floor/clear", json={"by": "op"})

    assert (paused.status_code, paused.json()["runner_id"], paused.json()["local_paused"]) == (200, runner_id, True)
    assert (cleared.status_code, cleared.json()["by"]) == (200, "op")
    assert served.stores[runner_id].latest_floor_clear() == FloorClear(_NOW, "op")
    assert served.stores[other].latest_floor_clear() is None
    assert served.request("GET", runner_id, "/runner").json()["pause"]["local"] is True
    assert served.request("GET", other, "/runner").json()["pause"]["local"] is False


def test_each_runners_dashboard_reads_its_own_state_and_asks_its_own_hub(served: _Served) -> None:
    served.request("PATCH", "rn_a", "/runner", json={"paused": True})

    boards = {runner_id: served.request("GET", runner_id, "/dashboard").json() for runner_id in _RUNNERS[::-1]}

    assert {runner_id: board["runner"]["runner_id"] for runner_id, board in boards.items()} == {
        runner_id: runner_id for runner_id in _RUNNERS
    }
    assert {runner_id: board["runner"]["pause"]["local"] for runner_id, board in boards.items()} == {
        "rn_a": True,
        "rn_b": False,
    }
    assert [board["fleet_summary"] for board in boards.values()] == [None, None]
    assert [url.split("/api/")[0] for url in served.forwarded] == [f"http://{r}.local" for r in _RUNNERS[::-1]]


def test_the_host_answers_its_flags_at_the_root_beside_both_runners_own_reads(served: _Served) -> None:
    assert served.client.get("/api/flags").status_code == 200
    for runner_id in _RUNNERS:
        assert served.request("GET", runner_id, "/harness-health").json() == {"items": []}
        assert served.request("GET", runner_id, "/takeovers").json() == {"items": []}
        assert served.request("GET", runner_id, "/selftests/nope").status_code == 404


def test_a_runners_harness_roles_stay_the_boot_sets_while_its_health_follows_the_published_one(
    tmp_path: Path,
) -> None:
    config = RunnerConfig(runner_id=FIXTURE_RUNNER_ID, root=tmp_path, db_url=HostLayout(tmp_path).default_db_url)
    migrated_store_at(config.db_url)
    with standalone_child(config) as child:
        sets = child.resolver.get(HarnessSets)
        boot = sets.current
        later = HarnessHealthResult.unprobed("later")
        republished = dataclasses.replace(
            boot, registry=HarnessRegistry({}), health=cast("HarnessHealthCache", {"later": later})
        )
        sets.publish(cast("HarnessAssemblyKey", object()), republished)

        assert child.resolver.get(IHarnessKnownRegistry) is boot.registry
        assert child.resolver.get(IHarnessSelfTestRegistry) is boot.registry
        assert child.resolver.get(IReadHarnessHealth).get("later") is later


def _not_wired(label: str) -> tuple[int, dict[str, str]]:
    return 503, {"detail": f"{label} not wired — start via `blizzard runner host`"}


_UNBOUND = (
    503,
    {"detail": "runner store is bound to no runner id — the host binds it from its configured id at startup"},
)
_PAUSE = {"paused": True}
_CLEAR = {"by": "op"}


@pytest.mark.parametrize(
    ("method", "path", "body", "label"),
    [
        ("PATCH", "/runner", _PAUSE, "runner status service"),
        ("GET", "/runner", None, "runner status service"),
        ("POST", "/runner/floor/clear", _CLEAR, "runner floor-clear service"),
        ("POST", "/chunks/ch_1/takeovers", {}, "takeover service"),
        ("PATCH", "/chunks/ch_1/takeovers/tk_1", None, "takeover service"),
        ("GET", "/takeovers", None, "runner status service"),
        ("POST", "/chunks/ch_1/requeues", None, "requeue service"),
        ("GET", "/harness-health", None, "harness health cache"),
        ("GET", "/dashboard", None, "runner status service"),
        ("POST", "/ticks", None, "runner stepper"),
    ],
)
def test_a_runner_with_nothing_wired_refuses_each_route_by_name(
    tmp_path: Path, method: str, path: str, body: dict[str, Any] | None, label: str
) -> None:
    with runner_client(create_runner_app(RunnerConfig(root=tmp_path, db_url="sqlite://"))) as client:
        response = client.request(method, "/api" + path, json=body)

    assert (response.status_code, response.json()) == _not_wired(label)


@pytest.mark.parametrize(
    ("path", "label"), [("/api/host/ticks", "host stepper"), ("/api/host/subscriptions/s/floor/clear", None)]
)
def test_a_host_with_nothing_wired_refuses_its_host_routes_by_name(
    tmp_path: Path, path: str, label: str | None
) -> None:
    with TestClient(create_runner_app(RunnerConfig(root=tmp_path, db_url="sqlite://"))) as client:
        response = client.post(path, json={})

    assert (response.status_code, response.json()) == _not_wired(label or "subscription floor-clear service")


class _Unbound:
    runner_id = None


#: A collaborator the route refuses before it is reached; any call on it fails the test.
_UNREACHED = cast("Any", object())


def _app(tmp_path: Path, *, stores: bool = False, services: dict[Any, Any] | None = None) -> FastAPI:
    db_url = f"sqlite:///{tmp_path / 'runner.db'}"
    config = RunnerConfig(root=tmp_path, db_url=db_url, runner_id="rn_a")
    return create_runner_app(config, store=make_store(db_url, "rn_a") if stores else None, services=services)


@pytest.mark.parametrize(
    ("method", "path", "body", "seams", "expected"),
    [
        ("PATCH", "/runner", _PAUSE, {IRunnerBinding | None: _Unbound()}, _UNBOUND),
        ("PATCH", "/runner", _PAUSE, {RunnerStatusService | None: _UNREACHED}, _not_wired("pause service")),
        ("POST", "/runner/floor/clear", _CLEAR, {IRunnerBinding | None: _Unbound()}, _UNBOUND),
        ("POST", "/chunks/ch_1/takeovers", {}, {TakeoverService: _UNREACHED}, _not_wired("runner store")),
        ("PATCH", "/chunks/ch_1/takeovers/tk_1", None, {TakeoverService: _UNREACHED}, _not_wired("runner store")),
        ("POST", "/chunks/ch_1/requeues", None, {RequeueService: _UNREACHED}, _not_wired("runner store")),
        ("GET", "/dashboard", None, {RunnerStatusService | None: _UNREACHED}, _not_wired("runner store")),
        (
            "POST",
            "/selftests",
            {"harness": "nope"},
            {IRunnerBinding | None: _Unbound()},
            (
                422,
                {
                    "type": UNKNOWN_HARNESS,
                    "title": "unknown harness",
                    "status": 422,
                    "detail": "unknown coding harness 'nope' — configured harnesses: (none configured)",
                    "code": "unknown_harness",
                },
            ),
        ),
    ],
)
def test_a_service_taken_ahead_of_another_is_refused_first(
    tmp_path: Path,
    method: str,
    path: str,
    body: dict[str, Any] | None,
    seams: dict[Any, Any],
    expected: tuple[int, dict[str, str]],
) -> None:
    with runner_client(_app(tmp_path, services=seams)) as client:
        response = client.request(method, "/api" + path, json=body)

    assert (response.status_code, response.json()) == expected


def test_a_dashboard_over_its_stores_refuses_its_absent_harness_health_by_name(tmp_path: Path) -> None:
    with runner_client(_app(tmp_path, stores=True, services={RunnerStatusService | None: _UNREACHED})) as client:
        response = client.get("/api/dashboard")

    assert (response.status_code, response.json()) == _not_wired("harness health cache")


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/runner", None),
        ("PATCH", "/runner", _PAUSE),
        ("POST", "/runner/floor/clear", _CLEAR),
        ("GET", "/dashboard", None),
        ("GET", "/harness-health", None),
        ("GET", "/takeovers", None),
        ("POST", "/chunks/ch_1/requeues", None),
        ("POST", "/ticks", None),
        ("GET", "/selftests/st_1", None),
    ],
)
def test_an_unknown_closed_or_halted_runner_is_refused_before_any_service(
    tmp_path: Path, method: str, path: str, body: dict[str, Any] | None
) -> None:
    halted = HaltedRunner("r-broken", "rn_h", ("has no hub token",))
    app = create_runner_app(RunnerConfig(root=tmp_path, db_url="sqlite://", runner_id="rn_a"), halted=(halted,))

    with TestClient(app) as client:
        unknown = client.request(method, "/runners/rn_unknown/api" + path, json=body)
        stopped = client.request(method, "/runners/rn_h/api" + path, json=body)
        (child,) = app.state.host_free_runners
        child.close()
        closed = client.request(method, "/runners/rn_a/api" + path, json=body)

    assert (unknown.status_code, unknown.json()) == (404, {"detail": "no runner rn_unknown on this host"})
    assert (stopped.status_code, stopped.json()) == (503, {"detail": halted.describe()})
    assert (closed.status_code, closed.json()) == (404, {"detail": "no runner rn_a on this host"})
