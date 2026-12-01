"""The telemetry and trace routes over their declared services: two runners on one app kept apart while sharing the
host's receiver and event broker, and each absent store or service refused by its own name, in order."""

from __future__ import annotations

import json
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from blizzard.foundation.clock import FixedClock, SystemMonotonicClock
from blizzard.foundation.platform_tracing.handle import DisabledPlatformTracing
from blizzard.foundation.tokens import TokenHash
from blizzard.foundation.trace_export.settings import TracingSettings
from blizzard.runner.api.wiring import ServedRunner
from blizzard.runner.app import runner_seams
from blizzard.runner.config import RunnerConfig
from blizzard.runner.events.broker import EventBroker
from blizzard.runner.harness.wiring import declared_telemetry_names
from blizzard.runner.host_config import HaltedRunner
from blizzard.runner.hub.identity import ICurrentRunnerIdentity, RunnerIdentity, RunnerIdentityHolder
from blizzard.runner.leases.model import NewLease
from blizzard.runner.process.internal.linux_process_probe import LinuxProcessProbe
from blizzard.runner.route_paths import runner_prefix
from blizzard.runner.tracing.received_export import DisabledReceivedTelemetryExport
from blizzard.runner.tracing.receiver_limits import ReceiverBounds, ReceiverCounter, SpanRateLimiter
from blizzard.runner.tracing.receiving import TelemetryReceiver
from blizzard.runner.tracing.status import LeaseTraceStatusReader
from tests.support.child_launch import CHILDREN
from tests.support.config_inputs import create_runner_app
from tests.support.runner_client import runner_client
from tests.support.runner_fakes import SqlAlchemyRunnerStore, make_store, make_stores
from tests.support.runner_mint import new_mint

_NOW = datetime(2026, 7, 19, 12, 0, 0, tzinfo=UTC)
_RUNNERS = ("rn_a", "rn_b")
_OTLP_PATHS = ("/v1/traces", "/v1/metrics", "/v1/logs")


def _token(runner_id: str) -> dict[str, str]:
    return {"X-Blizzard-Lease-Token": f"token-{runner_id}", "Content-Type": "application/json"}


def _mint(store: SqlAlchemyRunnerStore, runner_id: str) -> None:
    lease_id = f"lease_{runner_id}"
    store.record_mint(
        new_mint(
            NewLease(
                lease_id=lease_id,
                chunk_id=f"ch_{runner_id}",
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
                epoch=1,
                retries_max=2,
                created_at=_NOW,
            )
        )
    )
    store.record_lease_token(lease_id, TokenHash(f"token-{runner_id}").hex, _NOW)


def _receiver() -> TelemetryReceiver:
    clock = FixedClock(_NOW)
    return TelemetryReceiver(
        platform_tracing=DisabledPlatformTracing(),
        received_telemetry=DisabledReceivedTelemetryExport(),
        span_limiter=SpanRateLimiter(clock),
        span_counter=ReceiverCounter(),
        harness_span_counter=ReceiverCounter(),
        telemetry_names=declared_telemetry_names(),
        metric_bounds=ReceiverBounds.fresh(clock),
        log_bounds=ReceiverBounds.fresh(clock),
        clock=clock,
    )


def _served(
    tmp_path: Path,
    db_url: str,
    runner_id: str,
    *,
    trace_status: LeaseTraceStatusReader | None = None,
    identity: ICurrentRunnerIdentity | None = None,
) -> ServedRunner:
    store = make_store(db_url, runner_id)
    _mint(store, runner_id)
    stores = make_stores(store)
    return runner_seams(
        RunnerConfig(root=tmp_path, db_url=db_url, runner_id=runner_id),
        clock=FixedClock(_NOW),
        monotonic_clock=SystemMonotonicClock(),
        process=LinuxProcessProbe(),
        children=CHILDREN,
        runner_stores=stores,
        trace_status=trace_status,
        identity=identity,
    )


def _status_reader(db_url: str, runner_id: str, window: int) -> LeaseTraceStatusReader:
    return LeaseTraceStatusReader(
        settings=TracingSettings.of({}),
        leases=make_stores(make_store(db_url, runner_id)).lease_traces,
        clock=FixedClock(_NOW),
        replay_max_window=window,
    )


@pytest.fixture
def two_runners(tmp_path: Path) -> Generator[tuple[TestClient, FastAPI]]:
    db_url = f"sqlite:///{tmp_path / 'runner.db'}"
    runners = tuple(
        _served(
            tmp_path,
            db_url,
            runner_id,
            trace_status=_status_reader(db_url, runner_id, window),
            identity=RunnerIdentityHolder(RunnerIdentity(runner_id, runner_id, _NOW)),
        )
        for window, runner_id in enumerate(_RUNNERS, start=1)
    )
    app = create_runner_app(
        RunnerConfig(root=tmp_path, db_url=db_url),
        runners=runners,
        halted=(HaltedRunner("broken", "rn_broken", ("failed to start at worker_shell: no shell",)),),
        telemetry_receiver=_receiver(),
        events=EventBroker(),
    )
    with TestClient(app) as client:
        yield client, app


@pytest.mark.parametrize(("runner_id", "other"), [_RUNNERS, _RUNNERS[::-1]])
def test_each_runner_reads_its_own_leases_usage(
    two_runners: tuple[TestClient, FastAPI], runner_id: str, other: str
) -> None:
    client, _ = two_runners
    own = client.get(f"{runner_prefix(runner_id)}/api/leases/lease_{runner_id}/usage")
    foreign = client.get(f"{runner_prefix(other)}/api/leases/lease_{runner_id}/usage")

    assert (own.status_code, own.json()) == (200, {"lease_id": f"lease_{runner_id}", "items": []})
    assert (foreign.status_code, foreign.json()) == (404, {"detail": f"no lease lease_{runner_id}"})


def test_each_runner_answers_its_own_trace_status(two_runners: tuple[TestClient, FastAPI]) -> None:
    client, _ = two_runners
    windows = [
        client.get(f"{runner_prefix(runner_id)}/api/traces/status").json()["replay_max_window_seconds"]
        for runner_id in _RUNNERS
    ]

    assert windows == [1, 2]


@pytest.mark.parametrize("path", _OTLP_PATHS)
@pytest.mark.parametrize(("runner_id", "other"), [_RUNNERS, _RUNNERS[::-1]])
def test_the_shared_receiver_takes_a_lease_token_only_under_its_own_runner(
    two_runners: tuple[TestClient, FastAPI], runner_id: str, other: str, path: str
) -> None:
    client, _ = two_runners
    body = json.dumps({})

    own = client.post(runner_prefix(runner_id) + path, content=body, headers=_token(runner_id))
    foreign = client.post(runner_prefix(other) + path, content=body, headers=_token(runner_id))

    # Past authorization, the one host receiver answers for itself: platform tracing is off.
    assert own.status_code == 404 and "off" in own.json()["detail"]
    assert foreign.status_code == 403


def test_the_event_stream_takes_the_hosts_broker_and_shutdown_signal(
    two_runners: tuple[TestClient, FastAPI],
) -> None:
    client, app = two_runners
    broker = app.state.host_resolver.get(EventBroker | None)
    broker.publish("fact-changed", {"n": 1})
    app.state.shutdown.set()

    response = client.get("/api/events/stream")

    assert response.status_code == 200
    assert "event: fact-changed" in response.text


_ROUTES = (
    ("GET", "/api/traces/status"),
    ("POST", "/api/traces/replay"),
    ("GET", "/api/leases/lease_1/usage"),
    *(("POST", path) for path in _OTLP_PATHS),
)
_WINDOW = {"since": _NOW.isoformat(), "until": (_NOW + timedelta(minutes=1)).isoformat(), "dry_run": True}


@pytest.mark.parametrize(("method", "path"), _ROUTES)
@pytest.mark.parametrize(
    ("runner_id", "answer"),
    [
        ("rn_ghost", (404, "no runner rn_ghost on this host")),
        ("rn_broken", (503, "failed to start at worker_shell: no shell")),
    ],
)
def test_an_unknown_or_halted_runner_answers_as_on_any_runner_route(
    two_runners: tuple[TestClient, FastAPI], method: str, path: str, runner_id: str, answer: tuple[int, str]
) -> None:
    client, _ = two_runners
    response = client.request(method, runner_prefix(runner_id) + path, json=_WINDOW, headers=_token("rn_a"))

    assert response.status_code == answer[0]
    assert answer[1] in response.json()["detail"]


@pytest.mark.parametrize(("method", "path"), _ROUTES)
def test_a_drained_runner_answers_404(two_runners: tuple[TestClient, FastAPI], method: str, path: str) -> None:
    client, app = two_runners
    child, _ = app.state.host_free_runners
    child.close()

    response = client.request(method, runner_prefix("rn_a") + path, json=_WINDOW, headers=_token("rn_a"))

    assert (response.status_code, response.json()) == (404, {"detail": "no runner rn_a on this host"})


def _not_wired(label: str) -> tuple[int, dict[str, str]]:
    return 503, {"detail": f"{label} not wired — start via `blizzard runner host`"}


@pytest.mark.parametrize(
    ("method", "path", "label"),
    [
        ("GET", "/api/traces/status", "trace status reader"),
        ("POST", "/api/traces/replay", "trace replay"),
        ("GET", "/api/leases/lease_1/usage", "runner store"),
        *(("POST", path, "runner store") for path in _OTLP_PATHS),
    ],
)
def test_a_runner_with_nothing_wired_refuses_each_route_by_name(
    tmp_path: Path, method: str, path: str, label: str
) -> None:
    with runner_client(create_runner_app(RunnerConfig(root=tmp_path, db_url="sqlite://"))) as client:
        response = client.request(method, path, json=_WINDOW, headers=_token("rn_a"))

    assert (response.status_code, response.json()) == _not_wired(label)


@pytest.mark.parametrize("path", _OTLP_PATHS)
def test_a_missing_token_is_refused_403_ahead_of_any_store(tmp_path: Path, path: str) -> None:
    with runner_client(create_runner_app(RunnerConfig(root=tmp_path, db_url="sqlite://"))) as client:
        response = client.post(path, json={})

    assert (response.status_code, response.json()) == (403, {"detail": "presented token does not authorize a lease"})


@pytest.mark.parametrize("path", _OTLP_PATHS)
@pytest.mark.parametrize(
    ("receiver", "label"), [(False, "telemetry receiver"), (True, "runner identity")], ids=["receiver", "identity"]
)
def test_an_authorized_export_meets_the_receiver_then_the_identity_it_lacks(
    tmp_path: Path, path: str, receiver: bool, label: str
) -> None:
    db_url = f"sqlite:///{tmp_path / 'runner.db'}"
    app = create_runner_app(
        RunnerConfig(root=tmp_path, db_url=db_url),
        runners=(_served(tmp_path, db_url, "rn_a"),),
        telemetry_receiver=_receiver() if receiver else None,
    )
    with runner_client(app) as client:
        authorized = client.post(path, content="{}", headers=_token("rn_a"))
        unauthorized = client.post(path, content="{}", headers=_token("rn_ghost"))

    assert (authorized.status_code, authorized.json()) == _not_wired(label)
    assert unauthorized.status_code == 403
