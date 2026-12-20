"""The runner's trace operator surface (component tier): status and replay over the real routes and CLI verbs,
against closed leases written through the runner store and the in-memory exporter."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx2
import pytest
from click.testing import CliRunner
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.support import runner_trace_fixtures as fx
from tests.support.config_inputs import create_runner_app
from tests.support.runner_client import UntimedTestClient, runner_client
from tests.support.runner_fakes import SqlAlchemyRunnerStore, make_store
from tests.support.runner_trace_leases import closed_lease
from tests.support.scaffolding import InMemoryTraceExporter
from winter_fleet.cli.collaborators import CliCollaborators
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.harness_telemetry_outcome import HarnessTelemetryOutcome
from winter_fleet.foundation.trace_export.config import TracingConfig
from winter_fleet.foundation.trace_export.settings import TracingSettings
from winter_fleet.runner.cli.traces import harness_telemetry_lines, traces_group
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.harness.harness_telemetry_plan import HarnessTelemetryPlan
from winter_fleet.runner.hub.identity import RunnerIdentityHolder
from winter_fleet.runner.tracing.receiver_limits import ReceiverCount, ReceiverCounter
from winter_fleet.runner.tracing.replay import LeaseTraceReplay, ReplayUnavailable, ReplayWindowRefused
from winter_fleet.runner.tracing.status import LeaseTraceStatusReader
from winter_fleet.runner.tracing.sweep import LeaseTraceSweep
from winter_fleet.wire.traces import TRACE_REPLAY_FAILED, TRACE_REPLAY_UNAVAILABLE, TRACE_REPLAY_WINDOW_REFUSED

_CONFIG = TracingConfig(settle_seconds=0, sweep_seconds=60, max_lag_seconds=3600, replay_max_window=3600)
_SECRET = "https://user:hunter2@collector.example:4318/v1/traces?key=abc"


def _env(enabled: bool) -> dict[str, str]:
    return {"OTEL_EXPORTER_OTLP_ENDPOINT": _SECRET} if enabled else {}


class _Runner:
    def __init__(self, tmp_path: Path, *, on: bool = True) -> None:
        self.store: SqlAlchemyRunnerStore = make_store(
            f"sqlite:///{tmp_path / 'runner.db'}", runner_id=fx.REGISTERED.runner_id
        )
        self.clock = FixedClock(fx.at(1000))
        self.exporter = InMemoryTraceExporter()
        self.settings = TracingSettings.of(_env(on))
        self.store.record_runner_identity(fx.REGISTERED)
        self.identity = RunnerIdentityHolder(fx.REGISTERED)
        #: The tracing settings each sweep is started with.
        self.config = _CONFIG
        self.sweep = LeaseTraceSweep(
            leases=self.store,
            outbound=self.store,
            exporter=self.exporter,
            identity=self.identity,
            clock=self.clock,
        )
        self.replayer = LeaseTraceReplay(
            leases=self.store,
            exporter=self.exporter if on else None,
            identity=self.identity,
            clock=self.clock,
            config=lambda: _CONFIG,
        )
        self.status = LeaseTraceStatusReader(
            settings=self.settings, leases=self.store, clock=self.clock, replay_max_window=_CONFIG.replay_max_window
        )
        self._n = 0

    def close_lease(self) -> str:
        self._n += 1
        lease_id = f"lease-{self._n:02d}"
        now = self.clock.now()
        closed_lease(self.store, lease_id, opened=now - timedelta(minutes=1), closed=now)
        return lease_id

    def window(self, back: int = 60) -> tuple[datetime, datetime]:
        """A window ending at the clock, one second on from the last lease it closed."""
        self.clock.advance(timedelta(seconds=1))
        now = self.clock.now()
        return now - timedelta(seconds=back), now


def _app(runner: _Runner, tmp_path: Path) -> FastAPI:
    return create_runner_app(
        _config(tmp_path),
        services={LeaseTraceStatusReader: runner.status, LeaseTraceReplay: runner.replayer},
    )


def _client(runner: _Runner, tmp_path: Path) -> TestClient:
    """A client at the host's root — the door an operator verb reaches through."""
    return UntimedTestClient(_app(runner, tmp_path))


def _routes(runner: _Runner, tmp_path: Path) -> TestClient:
    """A client addressing the runner's own routes."""
    return runner_client(_app(runner, tmp_path))


def _config(tmp_path: Path) -> RunnerConfig:
    return RunnerConfig(root=tmp_path, db_url=f"sqlite:///{tmp_path / 'runner.db'}", hub_url="http://127.0.0.1:9")


def test_replay_ids_match_the_live_sweep_and_the_cursor_does_not_move(tmp_path: Path) -> None:
    runner = _Runner(tmp_path)
    runner.sweep.sweep(runner.config)
    runner.clock.advance(timedelta(seconds=1))
    runner.close_lease()
    runner.sweep.sweep(runner.config)
    live = [s.context.span_id for b in runner.exporter.batches for s in b]
    cursor = runner.store.newest_trace_cursor()
    runner.exporter.batches.clear()

    since, until = runner.window()
    result = runner.replayer.replay(since, until, dry_run=False)

    assert [s.context.span_id for b in runner.exporter.batches for s in b] == live
    assert result.leases == 1 and result.spans == len(live) and not result.failed
    assert runner.store.newest_trace_cursor() == cursor


def test_a_dry_run_counts_and_sends_nothing(tmp_path: Path) -> None:
    runner = _Runner(tmp_path)
    runner.close_lease()
    runner.close_lease()
    since, until = runner.window()

    result = runner.replayer.replay(since, until, dry_run=True)

    assert (result.leases, result.dry_run) == (2, True) and result.spans > 0
    assert runner.exporter.attempts == 0


def test_a_window_is_half_open_and_pages_by_the_batch_limit(tmp_path: Path) -> None:
    runner = _Runner(tmp_path)
    runner.replayer = LeaseTraceReplay(
        leases=runner.store,
        exporter=runner.exporter,
        identity=runner.identity,
        clock=runner.clock,
        config=lambda: TracingConfig(batch_limit=1, replay_max_window=3600),
    )
    runner.close_lease()
    runner.clock.advance(timedelta(seconds=10))
    runner.close_lease()
    closed_at = runner.clock.now()

    result = runner.replayer.replay(closed_at - timedelta(seconds=30), closed_at, dry_run=False)

    assert (result.leases, result.batches) == (1, 1)  # `until` itself is excluded


def test_an_over_long_or_inverted_window_is_refused_and_a_wet_replay_needs_an_exporter(tmp_path: Path) -> None:
    runner = _Runner(tmp_path, on=False)
    now = runner.clock.now()
    with pytest.raises(ReplayWindowRefused, match="replay_max_window"):
        runner.replayer.replay(now - timedelta(seconds=3601), now, dry_run=True)
    with pytest.raises(ReplayWindowRefused, match="after since"):
        runner.replayer.replay(now, now, dry_run=True)
    with pytest.raises(ReplayUnavailable):
        runner.replayer.replay(now - timedelta(seconds=1), now, dry_run=False)


def test_a_refusing_exporter_stops_the_replay_with_what_it_accepted(tmp_path: Path) -> None:
    runner = _Runner(tmp_path)
    runner.close_lease()
    runner.exporter.fail = True
    since, until = runner.window()

    result = runner.replayer.replay(since, until, dry_run=False)

    assert result.failed and (result.leases, result.spans, result.batches) == (0, 0, 0)


def test_status_reports_the_origin_only_the_cursor_lag_export_and_failure(tmp_path: Path) -> None:
    runner = _Runner(tmp_path)
    runner.sweep.sweep(runner.config)
    runner.clock.advance(timedelta(seconds=1))
    runner.close_lease()
    runner.sweep.sweep(runner.config)
    runner.clock.advance(timedelta(seconds=5))
    runner.close_lease()
    runner.exporter.fail = True
    runner.sweep.sweep(runner.config)

    read = runner.status.read()

    assert read.state == "enabled"
    assert read.endpoint == "https://collector.example:4318"
    assert read.last_export_span_count and read.last_export_at is not None
    assert read.last_error_ongoing and read.last_error_at is not None
    assert read.lag_seconds == 0.0
    assert read.cursor_at is not None
    assert "hunter2" not in repr(read) and "/v1/traces" not in repr(read)


def test_status_when_tracing_is_off_reads_the_settings_only(tmp_path: Path) -> None:
    read = _Runner(tmp_path, on=False).status.read()
    assert (read.state, read.endpoint, read.cursor_at, read.lag_seconds, read.last_error_at) == (
        "disabled",
        None,
        None,
        None,
        None,
    )


def test_the_routes_serve_and_refuse_an_unwired_runner(tmp_path: Path) -> None:
    runner = _Runner(tmp_path)
    runner.close_lease()
    since, until = runner.window()
    body = {"since": since.isoformat(), "until": until.isoformat(), "dry_run": True}

    with _routes(runner, tmp_path) as client:
        ok = client.get("/api/traces/status")
        told = client.post("/api/traces/replay", json=body)
        bad = client.post(
            "/api/traces/replay",
            json={"since": since.isoformat(), "until": (since + timedelta(days=2)).isoformat()},
        )
        future = client.post(
            "/api/traces/replay",
            json={
                "since": until.isoformat(),
                "until": (until + timedelta(hours=1)).isoformat(),
                "dry_run": False,
            },
        )

    assert ok.status_code == 200 and ok.json()["endpoint"] == "https://collector.example:4318"
    assert told.status_code == 200 and told.json()["leases"] == 1 and told.json()["dry_run"] is True
    assert bad.status_code == 422
    assert future.status_code == 422 and "future" in future.json()["detail"]
    assert runner.exporter.batches == []
    unwired = runner_client(create_runner_app(_config(tmp_path)))
    assert unwired.get("/api/traces/status").status_code == 503
    assert unwired.post("/api/traces/replay", json=body).status_code == 503


def test_the_replay_refuses_with_its_problem_types(tmp_path: Path) -> None:
    runner = _Runner(tmp_path)
    runner.close_lease()
    runner.exporter.fail = True
    since, until = runner.window()
    (tmp_path / "off").mkdir()
    off = _Runner(tmp_path / "off", on=False)
    off_since, off_until = off.window()

    with _routes(runner, tmp_path) as client:
        failed = client.post("/api/traces/replay", json={"since": since.isoformat(), "until": until.isoformat()})
        refused = client.post(
            "/api/traces/replay",
            json={"since": since.isoformat(), "until": (since + timedelta(days=2)).isoformat()},
        )
    with _routes(off, tmp_path / "off") as client:
        unavailable = client.post(
            "/api/traces/replay", json={"since": off_since.isoformat(), "until": off_until.isoformat()}
        )

    assert failed.status_code == 502
    assert failed.headers["content-type"] == "application/problem+json"
    failure = failed.json()
    assert failure["type"] == TRACE_REPLAY_FAILED
    assert (failure["detail"], failure["leases"], failure["spans"], failure["batches"]) == (
        "the trace exporter did not accept a batch; the replay stopped",
        0,
        0,
        0,
    )
    for response, status, kind in (
        (refused, 422, TRACE_REPLAY_WINDOW_REFUSED),
        (unavailable, 409, TRACE_REPLAY_UNAVAILABLE),
    ):
        assert response.status_code == status
        assert response.headers["content-type"] == "application/problem+json"
        assert response.json()["type"] == kind
        assert isinstance(response.json()["detail"], str)


def test_the_verbs_are_listed_under_runner_help() -> None:
    from winter_fleet.runner.cli import runner

    result = CliRunner().invoke(runner, ["traces", "--help"])
    assert result.exit_code == 0
    assert "status" in result.output and "replay" in result.output
    assert "traces" in CliRunner().invoke(runner, ["--help"]).output


def test_cli_status_and_replay_are_pure_clients(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runner = _Runner(tmp_path)
    runner.close_lease()
    from winter_fleet.runner.cli import daemon as daemon_module

    def reach(
        verb: str, directory: str, runner_url: str | None, trace: object, selector: str | None = None
    ) -> daemon_module.RunnerDaemon:
        return daemon_module.RunnerDaemon(verb, _client(runner, tmp_path), "test")

    monkeypatch.setattr(daemon_module.RunnerDaemon, "reach", staticmethod(reach))
    runner.clock.advance(timedelta(seconds=1))
    since = (runner.clock.now() - timedelta(seconds=60)).astimezone().replace(tzinfo=None)
    until = runner.clock.now().astimezone().replace(tzinfo=None)

    shown = CliRunner().invoke(traces_group, ["status"])
    replayed = CliRunner().invoke(
        traces_group, ["replay", "--since", since.isoformat(), "--until", until.isoformat(), "--dry-run"]
    )

    assert shown.exit_code == 0, shown.output
    assert "exporting to https://collector.example:4318" in shown.output and "hunter2" not in shown.output
    assert replayed.exit_code == 0, replayed.output
    assert "would tell 1 leases" in replayed.output


def _reach_the_runner(runner: _Runner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from winter_fleet.runner.cli import daemon as daemon_module

    def reach(
        verb: str, directory: str, runner_url: str | None, trace: object, selector: str | None = None
    ) -> daemon_module.RunnerDaemon:
        return daemon_module.RunnerDaemon(verb, _client(runner, tmp_path), "test")

    monkeypatch.setattr(daemon_module.RunnerDaemon, "reach", staticmethod(reach))


def _local(at: datetime) -> str:
    return at.astimezone().replace(tzinfo=None).isoformat()


def test_cli_splits_a_wide_range_into_windows_and_reports_each(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runner = _Runner(tmp_path)
    runner.close_lease()
    _reach_the_runner(runner, tmp_path, monkeypatch)
    runner.clock.advance(timedelta(seconds=1))
    until = runner.clock.now()
    since = until - timedelta(seconds=3600 * 2 + 1800)

    result = CliRunner().invoke(
        traces_group, ["replay", "--since", _local(since), "--until", _local(until), "--dry-run"]
    )

    assert result.exit_code == 0, result.output
    assert "window 1 of 3" in result.output and "window 3 of 3" in result.output
    assert "would tell 1 leases" in result.output


def test_cli_stops_on_a_failing_window_and_names_where_to_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = _Runner(tmp_path)
    runner.close_lease()
    runner.exporter.fail = True
    _reach_the_runner(runner, tmp_path, monkeypatch)
    runner.clock.advance(timedelta(seconds=1))
    until = runner.clock.now()
    since = until - timedelta(seconds=3600 * 2 + 1800)
    failing = since + timedelta(seconds=3600 * 2)

    result = CliRunner().invoke(traces_group, ["replay", "--since", _local(since), "--until", _local(until)])

    assert result.exit_code != 0
    assert "window 3 of 3" in result.output
    assert f"resume with --since {failing.astimezone().strftime('%Y-%m-%dT%H:%M:%S')}" in result.output


def test_cli_reports_a_replay_before_the_first_registration_as_unavailable_not_as_tracing_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = _Runner(tmp_path)
    runner.close_lease()
    runner.replayer = LeaseTraceReplay(
        leases=runner.store,
        exporter=runner.exporter,
        identity=RunnerIdentityHolder(),
        clock=runner.clock,
        config=lambda: _CONFIG,
    )
    _reach_the_runner(runner, tmp_path, monkeypatch)
    since, until = runner.window()

    result = CliRunner().invoke(
        traces_group, ["replay", "--since", _local(since), "--until", _local(until), "--dry-run"]
    )

    assert result.exit_code != 0
    assert "replay unavailable: this runner has not registered with its hub yet" in result.output
    assert "tracing is off" not in result.output


@pytest.mark.parametrize("failure", ["timeout", "unmapped status"])
def test_cli_names_where_to_resume_when_a_window_request_itself_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    from winter_fleet.runner.cli import daemon as daemon_module

    runner = _Runner(tmp_path)
    client = _client(runner, tmp_path)

    def post(url: str, **kwargs: object) -> httpx2.Response:
        if failure == "timeout":
            raise httpx2.ReadTimeout("timed out")
        return httpx2.Response(500, json={}, request=httpx2.Request("POST", url))

    def reach(
        verb: str, directory: str, runner_url: str | None, trace: object, selector: str | None = None
    ) -> daemon_module.RunnerDaemon:
        return daemon_module.RunnerDaemon(verb, client, "test")

    monkeypatch.setattr(daemon_module.RunnerDaemon, "reach", staticmethod(reach))
    monkeypatch.setattr(client, "post", post)
    runner.clock.advance(timedelta(seconds=1))
    until = runner.clock.now()
    since = until - timedelta(seconds=3600 + 1800)

    result = CliRunner().invoke(traces_group, ["replay", "--since", _local(since), "--until", _local(until)])

    assert result.exit_code != 0
    assert "window 1 of 2" in result.output
    assert f"resume with --since {since.astimezone().strftime('%Y-%m-%dT%H:%M:%S')}" in result.output


_PLAN = HarnessTelemetryPlan(
    traces=HarnessTelemetryOutcome.CAPTURED,
    metrics=HarnessTelemetryOutcome.OPERATOR_CONFIGURED,
    logs=HarnessTelemetryOutcome.NO_RUNNER_DESTINATION,
)


def _reader_with_plan(runner: _Runner, plan: HarnessTelemetryPlan | None) -> LeaseTraceStatusReader:
    spans, points = ReceiverCounter(), ReceiverCounter()
    spans.record(accepted=3, dropped=1)
    points.record(accepted=7, dropped=0)
    return LeaseTraceStatusReader(
        settings=runner.settings,
        leases=runner.store,
        clock=runner.clock,
        receiver=ReceiverCounter(),
        harness_telemetry=plan,
        harness_span_receiver=spans,
        metric_receiver=points,
        log_receiver=ReceiverCounter(),
    )


def test_status_carries_the_plan_and_each_signals_receiver_count(tmp_path: Path) -> None:
    runner = _Runner(tmp_path)
    harness = _reader_with_plan(runner, _PLAN).read().harness_telemetry

    assert harness is not None and harness.plan == _PLAN
    counts = {signal.value: (c.accepted, c.dropped) for signal, c in harness.receivers.items()}
    assert counts == {"traces": (3, 1), "metrics": (7, 0), "logs": (0, 0)}
    assert _reader_with_plan(runner, None).read().harness_telemetry is None


def test_the_status_route_serves_the_runner_only_harness_telemetry_block(tmp_path: Path) -> None:
    runner = _Runner(tmp_path)
    runner.status = _reader_with_plan(runner, _PLAN)

    with _routes(runner, tmp_path) as client:
        body = client.get("/api/traces/status").json()

    assert body["harness_telemetry"] == {
        "traces": {"outcome": "captured", "accepted": 3, "dropped": 1},
        "metrics": {"outcome": "operator_configured", "accepted": 7, "dropped": 0},
        "logs": {"outcome": "no_runner_destination", "accepted": 0, "dropped": 0},
    }


def test_the_status_route_omits_the_block_where_no_plan_is_wired(tmp_path: Path) -> None:
    runner = _Runner(tmp_path)
    with _routes(runner, tmp_path) as client:
        assert client.get("/api/traces/status").json()["harness_telemetry"] is None


def test_the_verb_names_each_signals_outcome(tmp_path: Path) -> None:
    runner = _Runner(tmp_path)
    runner.status = _reader_with_plan(runner, _PLAN)
    body = _routes(runner, tmp_path).get("/api/traces/status").json()

    from winter_fleet.wire.runner_traces import HarnessTelemetryStatus

    assert harness_telemetry_lines(HarnessTelemetryStatus.model_validate(body["harness_telemetry"])) == [
        "harness telemetry:",
        "  traces: captured  (3 spans accepted, 1 dropped)",
        "  metrics: operator-configured (not captured)",
        "  logs: no runner destination (not captured)",
    ]
    off = harness_telemetry_lines(
        HarnessTelemetryStatus.model_validate(
            {s: {"outcome": "off", "accepted": 0, "dropped": 0} for s in ("traces", "metrics", "logs")}
        )
    )
    assert off == ["harness telemetry: off"]
    assert harness_telemetry_lines(None) == []


def test_the_status_reports_the_receivers_tally_when_a_counter_is_wired(tmp_path: Path) -> None:
    runner = _Runner(tmp_path)
    counter = ReceiverCounter()
    counter.record(accepted=3, dropped=2)
    wired = LeaseTraceStatusReader(settings=runner.settings, leases=runner.store, clock=runner.clock, receiver=counter)

    assert wired.read().receiver == ReceiverCount(3, 2)
    assert runner.status.read().receiver is None
    counter.record(accepted=1, dropped=0)
    assert wired.read().receiver == ReceiverCount(4, 2)


def test_cli_replay_judges_until_against_the_collaborators_wall_clock(tmp_path: Path) -> None:
    now = datetime(2026, 7, 12, 12, 0, 0, tzinfo=UTC)
    collaborators = replace(CliCollaborators.production(), wall_clock=FixedClock(now))
    until = (now + timedelta(seconds=1)).astimezone().replace(tzinfo=None).isoformat()

    result = CliRunner().invoke(
        traces_group,
        ["replay", "--since", "2026-07-12T00:00:00", "--until", until, "--runner-url", "http://127.0.0.1:1"],
        obj=collaborators,
    )

    assert result.exit_code != 0
    assert "until must not be in the future" in result.output

    inverted = CliRunner().invoke(
        traces_group,
        [
            "replay",
            "--since",
            (now + timedelta(hours=2)).astimezone().replace(tzinfo=None).isoformat(),
            "--until",
            (now + timedelta(hours=1)).astimezone().replace(tzinfo=None).isoformat(),
            "--runner-url",
            "http://127.0.0.1:1",
        ],
        obj=collaborators,
    )

    assert inverted.exit_code != 0
    assert "until must be after since" in inverted.output
