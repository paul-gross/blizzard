"""The host record's entries take effect at pass boundaries: each pass works from the snapshot taken at its start."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from structlog.testing import capture_logs

import winter_fleet.runner.loop_wiring as loop_wiring
from tests.support.composed_host import (
    build_host_process,
    config_of,
    host_get,
    host_runners,
    host_tick_of,
    open_host,
    runner_child,
    runner_get,
    running_host_service,
    settings_application,
)
from tests.support.config_inputs import load_host_config
from tests.support.host_files import TEST_RUNNER_ID, write_minimal_host
from tests.support.host_seed import seed_host, seed_runners
from tests.support.hub_tokens import seal_runner_token
from tests.support.loop_roots import runner_threads, stepper_of
from tests.support.marks import mark_images
from tests.support.runner_fakes import make_store
from tests.support.runner_mint import new_mint
from tests.support.runner_units import host_settings_unit, transactions_over
from tests.support.straddle import read_straddling
from winter_fleet.foundation.clock import SystemClock
from winter_fleet.foundation.settings_record.vocabulary import Change
from winter_fleet.foundation.sweep_passes import SweepPassOutcome
from winter_fleet.foundation.trace_export.config import TracingConfig
from winter_fleet.runner.app import build_hosted_app
from winter_fleet.runner.auth.session import SessionLength
from winter_fleet.runner.cli.runtime import tick_interval
from winter_fleet.runner.composition import HostProcess
from winter_fleet.runner.config_keys import HOST_REGISTRY
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.host_config import BuiltRunner, HostConfig
from winter_fleet.runner.host_records_live import HostRecordsReconcile
from winter_fleet.runner.host_root import OpenedHost
from winter_fleet.runner.host_settings_reader import HostSettingsInForce, HostSettingsReader
from winter_fleet.runner.hosting.service import IHostRunnerHub
from winter_fleet.runner.hub.identity import RunnerIdentity
from winter_fleet.runner.leases.activity import LocalLeaseService
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.lifecycle.identity_check import IdentityCheck
from winter_fleet.runner.loop.context import LoopContext
from winter_fleet.runner.loop.step_passes import HostPassStepper
from winter_fleet.runner.loop.wake import WakeSignal, WakeSignals
from winter_fleet.runner.loop_wiring import LoopContextFactory, ResumeMarking, with_loop_context
from winter_fleet.runner.process.child_env import ToolProfileHolder
from winter_fleet.runner.settings.authoring import HostSettingsAuthoring
from winter_fleet.runner.settings_reader import RunnerSettingsReader
from winter_fleet.runner.store.internal.identity_store import RunnerIdentityStore
from winter_fleet.runner.stores import HostStores
from winter_fleet.runner.tracing.receiving import TelemetryReceiver
from winter_fleet.runner.tracing.replay import LeaseTraceReplay

pytestmark = pytest.mark.usefixtures("hub_without_sign_in")


def _host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, top: str = "") -> HostProcess:
    return build_host_process(*_seeded(tmp_path, monkeypatch, top))


def _opened(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, top: str = "") -> OpenedHost:
    return open_host(*_seeded(tmp_path, monkeypatch, top))


def _seeded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, top: str) -> tuple[HostConfig, list[BuiltRunner]]:
    url = f"sqlite:///{tmp_path / 'runner.db'}"
    write_minimal_host(tmp_path, top=f'db_url = "{url}"\n{top}')
    store = make_store(url, TEST_RUNNER_ID)
    seal_runner_token(tmp_path, url, TEST_RUNNER_ID, "test-token")
    config = load_host_config(tmp_path)
    RunnerIdentityStore(store.connections).record_runner_identity(
        RunnerIdentity(TEST_RUNNER_ID, config.runners[0].name, datetime.now(UTC))
    )
    config = seed_host(config, {}, clock=SystemClock())
    ready, halted = seed_runners(config, clock=SystemClock())
    assert not halted
    return config, ready


def _write(host: HostProcess, **sets: object) -> int:
    reader = host.infrastructure.resolver.get(HostSettingsReader)
    settings = host_get(host, HostStores).settings
    with host_settings_unit(settings) as tx:
        settings.write(
            Change("edit", sets={key.replace("__", "."): value for key, value in sets.items()}),
            if_match=settings.revision(),
            validate=reader.validate,
            door="api",
            actor="test",
            transaction=tx,
        )
    return settings.revision()


def test_an_apply_committed_while_a_pass_takes_its_snapshot_is_not_seen_in_part(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened = _opened(tmp_path, monkeypatch)
    host = opened.host
    hosted = build_hosted_app(config_of(host_runners(host)[0]), opened)
    reader = host.infrastructure.resolver.get(HostSettingsReader)
    application = settings_application(host)
    assert application is not None
    (tmp_path / "ws-new").mkdir()
    document = {
        "tracing": {"batch_limit": 40},
        "workspace": [{"id": "ws-new", "root": str(tmp_path / "ws-new")}],
    }
    try:
        before = reader.snapshot_record()

        straddled = read_straddling(
            host.infrastructure.resolver.get(Engine),
            reader.snapshot_record,
            after="FROM host_settings ",
            write=lambda: application.apply(document, actor="test", dry_run=False),
        )

        assert straddled == before
        after = reader.snapshot_record()
        assert after.revision == before.revision + 1
        assert after.records is not None
        assert "ws-new" in [record.key for record in after.records.workspaces]
    finally:
        hosted.close()
        opened.close()


def test_a_transcripts_or_worker_stdout_write_reaches_the_next_runner_tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened = _opened(tmp_path, monkeypatch, "[worker_stdout]\nretention_days = 3")
    host = opened.host
    hosted = build_hosted_app(config_of(host_runners(host)[0]), opened)
    seen: list[tuple[int | None, int, int | None]] = []

    def observe(ctx: LoopContext) -> None:
        config = ctx.config
        seen.append(
            (config.host_settings_revision, config.worker_stdout_retention_days, config.transcript_record_max_bytes)
        )

    monkeypatch.setattr(loop_wiring, "tick", observe)
    try:
        assert hosted.steppers[0].request().outcome is SweepPassOutcome.COMPLETED
        revision = _write(host, worker_stdout__retention_days=9, transcripts__record_max_bytes=4096)
        assert hosted.steppers[0].request().outcome is SweepPassOutcome.COMPLETED
        assert seen == [(1, 3, None), (revision, 9, 4096)]
    finally:
        hosted.close()
        opened.close()


def test_a_session_seconds_write_reaches_the_next_sign_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    host = _host(tmp_path, monkeypatch, "[auth]\nsession_seconds = 600")
    try:
        length = host.infrastructure.resolver.get(SessionLength)
        assert length.current() == timedelta(seconds=600)
        _write(host, auth__session_seconds=1200)
        assert length.current() == timedelta(seconds=1200)
    finally:
        host.close()


class _SweepSpy:
    def __init__(self, during: list[object]) -> None:
        self.seen: list[TracingConfig] = []
        self._during = during

    def sweep(self, config: TracingConfig) -> None:
        self.seen.append(config)
        if self._during:
            # A write landing while this sweep runs: this sweep keeps the snapshot it started with.
            action = self._during.pop()
            assert callable(action)
            action()


def _recording_hub_timeouts(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The timeout each hub request is sent under, the hub answering none of them."""
    sent: list[float] = []

    def unreachable(transport: httpx2.HTTPTransport, request: httpx2.Request) -> httpx2.Response:
        sent.append(request.extensions["timeout"]["read"])
        raise httpx2.ConnectError("down", request=request)

    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", unreachable)
    return sent


def test_a_loop_timeout_write_reaches_the_next_tick_and_the_next_drain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened = _opened(tmp_path, monkeypatch, "hub_timeout_seconds = 12")
    host = opened.host
    hosted = build_hosted_app(config_of(host_runners(host)[0]), opened)
    sent = _recording_hub_timeouts(monkeypatch)
    drains: list[float] = []
    build = LoopContextFactory.build

    def recording(*args: Any, **kwargs: Any) -> LoopContext:
        ctx = build(*args, **kwargs)
        drains.append(ctx.config.shutdown_drain_seconds)
        return ctx

    monkeypatch.setattr(LoopContextFactory, "build", recording)
    try:
        stepper = hosted.steppers[0]
        marking = runner_child(host_runners(host)[0]).resolver.get(ResumeMarking)
        assert stepper.request().outcome is SweepPassOutcome.COMPLETED
        assert set(sent) == {12} and drains[-1] == 60 and marking.drain_seconds() == 60

        _write(host, hub_timeout_seconds=7, shutdown_drain_seconds=5)
        sent.clear()

        assert stepper.request().outcome is SweepPassOutcome.COMPLETED
        assert set(sent) == {7} and drains[-1] == 5 and marking.drain_seconds() == 5
    finally:
        hosted.close()
        opened.close()


def test_a_workers_write_reaches_the_next_tick_the_lease_list_and_the_next_startup_marking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened = _opened(tmp_path, monkeypatch)
    host = opened.host
    hosted = build_hosted_app(config_of(host_runners(host)[0]), opened)
    seen: list[tuple[int, int]] = []

    def observe(ctx: LoopContext) -> None:
        seen.append((ctx.config.hung_after_seconds, ctx.config.no_progress_after_seconds))

    monkeypatch.setattr(loop_wiring, "tick", observe)
    try:
        stepper = hosted.steppers[0]
        child = runner_child(host_runners(host)[0])
        leases = child.resolver.get(LocalLeaseService)
        marking = child.resolver.get(ResumeMarking)
        store = make_store(f"sqlite:///{tmp_path / 'runner.db'}", TEST_RUNNER_ID)
        idle_since = datetime.now(UTC) - timedelta(seconds=600)
        store.record_mint(
            new_mint(
                NewLease(
                    lease_id="lease_1",
                    chunk_id="ch_1",
                    graph_id="gr_1",
                    node_id="nd_build",
                    node_name="build",
                    epoch=1,
                    retries_max=2,
                    created_at=idle_since,
                )
            )
        )
        store.record_spawn(
            "lease_1",
            pid=2**30,
            process_start_time="gone",
            session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
            spawned_at=idle_since,
        )
        assert stepper.request().outcome is SweepPassOutcome.COMPLETED
        assert leases.list_active()[0].stale_after == marking.hung_after() == timedelta(seconds=3600)

        _write(host, workers__hung_after_seconds=120, workers__no_progress_after_seconds=30)

        assert stepper.request().outcome is SweepPassOutcome.COMPLETED
        assert seen == [(3600, 900), (120, 30)]
        assert leases.list_active()[0].stale_after == marking.hung_after() == timedelta(seconds=120)
        # Idle for 600s: stalled already under 120, a crash orphan under 1200.
        assert marking.on_startup() == 0
        _write(host, workers__hung_after_seconds=1200)
        assert marking.on_startup() == 1
    finally:
        hosted.close()
        opened.close()


def test_an_operator_verbs_pass_calls_the_hub_under_the_live_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = _host(tmp_path, monkeypatch, "hub_timeout_seconds = 12")
    child = runner_child(host_runners(host)[0])
    sent = _recording_hub_timeouts(monkeypatch)
    try:
        _write(host, hub_timeout_seconds=7)

        with_loop_context(child, lambda ctx: IdentityCheck(ctx).run())

        assert set(sent) == {7}
    finally:
        host.close()


def test_a_tracing_write_reaches_the_next_sweep_and_not_the_running_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = _host(tmp_path, monkeypatch, "[tracing]\nbatch_limit = 10")
    runner = host_runners(host)[0]
    during: list[object] = [lambda: _write(host, tracing__batch_limit=20, tracing__sweep_seconds=2)]
    spy = _SweepSpy(during)
    stepper = stepper_of(runner, config_of(runner), trace_sweep=cast(Any, spy))
    try:
        stepper.timed_trace_sweep()
        assert (spy.seen[-1].batch_limit, spy.seen[-1].sweep_seconds) == (10, 60)
        stepper.timed_trace_sweep()
        assert (spy.seen[-1].batch_limit, spy.seen[-1].sweep_seconds) == (20, 2)
        assert spy.seen[0].batch_limit == 10
    finally:
        stepper.close()
        host.close()


def test_a_trace_sweep_keeps_its_last_good_tracing_when_a_revision_does_not_resolve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = _host(tmp_path, monkeypatch, "[tracing]\nbatch_limit = 10")
    runner = host_runners(host)[0]
    spy = _SweepSpy([])
    stepper = stepper_of(runner, config_of(runner), trace_sweep=cast(Any, spy))
    reader = runner_child(runner).resolver.get(RunnerSettingsReader | None)
    assert reader is not None
    try:
        stepper.timed_trace_sweep()

        def unresolvable(*_args: object, **_kwargs: object) -> object:
            raise ValueError("revision does not resolve")

        monkeypatch.setattr(reader, "resolve_pair", unresolvable)
        with capture_logs() as logs:
            stepper.timed_trace_sweep()
            stepper.timed_trace_sweep()
        assert [config.batch_limit for config in spy.seen] == [10, 10, 10]
        assert [entry["event"] for entry in logs if entry["log_level"] == "error"] == [
            "trace sweep settings did not resolve"
        ]
    finally:
        stepper.close()
        host.close()


def test_a_tracing_write_reaches_the_next_replay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    host = _host(tmp_path, monkeypatch)
    runner = host_runners(host)[0]
    try:
        _write(host, tracing__replay_max_window=60)
        since = datetime(2026, 1, 1, tzinfo=UTC)
        with pytest.raises(ValueError, match="60"):
            runner_get(runner, LeaseTraceReplay).replay(since, since.replace(hour=2), dry_run=True)
    finally:
        host.close()


def test_a_harness_telemetry_write_reaches_the_next_resolution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    host = _host(tmp_path, monkeypatch)
    reader = runner_child(host_runners(host)[0]).resolver.get(RunnerSettingsReader | None)
    assert reader is not None
    try:
        before, config = reader.snapshot_pair()
        assert config.tracing.harness_telemetry is False
        revision = _write(host, tracing__harness_telemetry=True)
        after, config = reader.snapshot_pair()
        assert (before.runner.revision, after.host_revision()) == (after.runner.revision, revision)
        assert config.tracing.harness_telemetry is True
        # The snapshot already held resolves as it did, so a pass started before the write is unchanged.
        assert reader.resolve_pair(before).tracing.harness_telemetry is False
    finally:
        host.close()


def test_a_tools_write_reaches_the_next_host_tool_child_and_not_a_running_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BZ_TOOL_PROFILE_PROBE", "on")
    opened = _opened(tmp_path, monkeypatch)
    host = opened.host
    hosted = build_hosted_app(config_of(host_runners(host)[0]), opened)
    try:
        assert hosted.root.owner.resolver.get(HostPassStepper) is not None
        running = host_get(host, ToolProfileHolder).current()
        assert "BZ_TOOL_PROFILE_PROBE" not in running.variables
        revision = _write(host, tools__env_passthrough=["BZ_TOOL_PROFILE_PROBE"])
        # Written, but not in force until the host tick's next snapshot.
        assert host_get(host, ToolProfileHolder).current() is running
        assert hosted.root.owner.resolver.get(HostPassStepper).request().outcome is SweepPassOutcome.COMPLETED
        assert host_get(host, ToolProfileHolder).current().variables["BZ_TOOL_PROFILE_PROBE"] == "on"
        assert "BZ_TOOL_PROFILE_PROBE" not in running.variables
        in_force = host.infrastructure.resolver.get(HostSettingsInForce)
        assert in_force.revision == revision
        assert in_force.since is not None
    finally:
        hosted.close()
        opened.close()


def test_an_edited_seeded_host_key_in_the_file_changes_nothing_after_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = _host(tmp_path, monkeypatch, "[worker_stdout]\nretention_days = 3")
    host.close()
    url = f"sqlite:///{tmp_path / 'runner.db'}"
    write_minimal_host(tmp_path, top=f'db_url = "{url}"\n[worker_stdout]\nretention_days = 8')
    config = seed_host(load_host_config(tmp_path), {}, clock=SystemClock())
    ready, _ = seed_runners(config, clock=SystemClock())
    restarted = build_host_process(config, ready)
    try:
        assert config.worker_stdout.retention_days == 3
        assert config_of(host_runners(restarted)[0]).worker_stdout_retention_days == 3
    finally:
        restarted.close()


def test_a_tick_seconds_write_from_an_hour_to_a_second_takes_hold_without_waiting_the_hour(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened = _opened(tmp_path, monkeypatch, "tick_seconds = 3600")
    host = opened.host
    hosted = build_hosted_app(config_of(host_runners(host)[0]), opened)
    held = host.infrastructure.resolver.get(HostSettingsInForce)
    wakes = host.infrastructure.resolver.get(WakeSignals)
    assert hosted.root.owner.resolver.get(HostPassStepper) is not None
    ticks = threading.Semaphore(0)
    host_passes = threading.Semaphore(0)

    def counted(ctx: LoopContext) -> None:
        ticks.release()

    monkeypatch.setattr(loop_wiring, "tick", counted)
    host_pass = hosted.root.owner.resolver.get(HostPassStepper)

    class _CountedHostPass:
        def timed(self) -> None:
            host_pass.timed()
            host_passes.release()

    threads = runner_threads(host, hosted.steppers[0])
    host_driver = host_tick_of(host, interval=tick_interval(held.reader), stepper=cast(Any, _CountedHostPass()))
    threads.start()
    host_driver.start()
    try:
        assert ticks.acquire(timeout=10) and host_passes.acquire(timeout=10)
        authoring = HostSettingsAuthoring(
            held.reader,
            host_get(host, HostStores).settings,
            HOST_REGISTRY,
            transactions_over(host_get(host, HostStores).settings),
            mark_images(),
            drivers=wakes,
        )
        authoring.edit(
            {"tick_seconds": 1},
            frozenset(),
            if_match=host_get(host, HostStores).settings.revision(),
            door="api",
            actor="test",
        )
        # Both drivers were waiting out the hour; the write wakes each onto the new second.
        assert ticks.acquire(timeout=10) and ticks.acquire(timeout=10)
        assert host_passes.acquire(timeout=10)
    finally:
        host_driver.stop()
        threads.stop()
        hosted.close()
        opened.close()


def test_a_write_not_naming_an_interval_wakes_no_driver(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    host = _host(tmp_path, monkeypatch)
    held = host.infrastructure.resolver.get(HostSettingsInForce)
    wakes = host.infrastructure.resolver.get(WakeSignals)
    signal = wakes.signal()
    try:
        authoring = HostSettingsAuthoring(
            held.reader,
            host_get(host, HostStores).settings,
            HOST_REGISTRY,
            transactions_over(host_get(host, HostStores).settings),
            mark_images(),
            drivers=wakes,
        )
        authoring.edit(
            {"worker_stdout.retention_days": 4},
            frozenset(),
            if_match=host_get(host, HostStores).settings.revision(),
            door="api",
            actor="test",
        )
        assert not signal.event.is_set()
        authoring.edit(
            {"tracing.sweep_seconds": 5},
            frozenset(),
            if_match=host_get(host, HostStores).settings.revision(),
            door="api",
            actor="test",
        )
        assert signal.event.is_set()
    finally:
        host.close()


def test_a_tracing_write_reaches_the_next_worker_export(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    host = _host(tmp_path, monkeypatch)
    try:
        before = host_get(host, TelemetryReceiver).tracing()
        assert (before.harness_telemetry, before.worker_programs, dict(before.mapped_services)) == (False, False, {})
        _write(
            host,
            tracing__harness_telemetry=True,
            tracing__worker_programs=True,
            tracing__worker_program_services={"winter": "winter-cli"},
        )
        after = host_get(host, TelemetryReceiver).tracing()
        assert (after.harness_telemetry, after.worker_programs) == (True, True)
        assert dict(after.mapped_services) == {"winter": "winter-cli"}
    finally:
        host.close()


def test_one_reader_and_one_wake_registry_serve_the_daemon_graph(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened = _opened(tmp_path, monkeypatch)
    host = opened.host
    hosted = build_hosted_app(config_of(host_runners(host)[0]), opened)
    try:
        resolver = host.infrastructure.resolver
        reader = resolver.get(HostSettingsReader)
        wakes = resolver.get(WakeSignals)
        in_force = resolver.get(HostSettingsInForce)
        authoring = resolver.get(HostSettingsAuthoring)
        application = settings_application(host)
        runner_reader = runner_child(host_runners(host)[0]).resolver.get(RunnerSettingsReader | None)
        records = resolver.get(HostRecordsReconcile)
        assert application is not None and runner_reader is not None and records is not None
        running = running_host_service(reader.host, host, cast(IHostRunnerHub, object()))

        assert in_force.reader is reader
        assert resolver.get(cast("type[HostSettingsInForce | None]", HostSettingsInForce | None)) is in_force
        assert resolver.get(cast("type[HostSettingsAuthoring | None]", HostSettingsAuthoring | None)) is authoring
        assert runner_reader.host_settings is reader
        assert cast(Any, records)._reader is reader
        judge: Any = application._judge  # pyright: ignore[reportPrivateUsage]  # composition identity
        assert judge._host is reader
        judged: Any = cast(Any, running.settings).host
        assert judged.__self__ is reader
        assert cast(Any, authoring)._reader is reader
        assert cast(Any, authoring)._drivers is wakes
        assert cast(Any, application)._drivers is wakes
    finally:
        hosted.close()
        opened.close()


class _IdleSweep:
    def sweep(self, config: TracingConfig) -> None:
        return None


@pytest.mark.parametrize("door", ["authoring", "apply"])
def test_a_committed_interval_write_wakes_every_driver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, door: str
) -> None:
    opened = _opened(tmp_path, monkeypatch)
    host = opened.host
    hosted = build_hosted_app(config_of(host_runners(host)[0]), opened)
    wakes = host.infrastructure.resolver.get(WakeSignals)
    signals: list[WakeSignal] = []
    new_signal = wakes.signal

    def recording() -> WakeSignal:
        signals.append(new_signal())
        return signals[-1]

    monkeypatch.setattr(wakes, "signal", recording)
    stepper = stepper_of(host_runners(host)[0], trace_sweep=cast(Any, _IdleSweep()))
    try:
        # Built, never started: the runner's tick, its trace sweep and the host tick, each on its own signal.
        runner_threads(host, stepper)
        host_tick_of(host, interval=tick_interval(host.infrastructure.resolver.get(HostSettingsReader)))
        assert len(signals) == 3 and not any(signal.event.is_set() for signal in signals)
        if door == "authoring":
            host.infrastructure.resolver.get(HostSettingsAuthoring).edit(
                {"tick_seconds": 2},
                frozenset(),
                if_match=host_get(host, HostStores).settings.revision(),
                door="api",
                actor="test",
            )
        else:
            application = settings_application(host)
            assert application is not None
            application.apply({"tick_seconds": 2}, actor="test", dry_run=False)
        assert all(signal.event.is_set() for signal in signals)
    finally:
        hosted.close()
        opened.close()


def test_a_host_revision_that_does_not_resolve_keeps_the_last_in_force_and_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened = _opened(tmp_path, monkeypatch, "tick_seconds = 5")
    host = opened.host
    hosted = build_hosted_app(config_of(host_runners(host)[0]), opened)
    try:
        assert hosted.root.owner.resolver.get(HostPassStepper) is not None
        in_force = host.infrastructure.resolver.get(HostSettingsInForce)
        assert hosted.root.owner.resolver.get(HostPassStepper).request().outcome is SweepPassOutcome.COMPLETED
        good, settings = in_force.revision, host_get(host, HostStores).settings
        # Committed past the record's validator, as a revision a newer build wrote would be.
        with host_settings_unit(settings) as tx:
            settings.write(
                Change("edit", sets={"tick_seconds": "soon"}),
                if_match=settings.revision(),
                validate=lambda entries: {},
                door="api",
                actor="test",
                transaction=tx,
            )
        with capture_logs():
            assert hosted.root.owner.resolver.get(HostPassStepper).request().outcome is SweepPassOutcome.COMPLETED
        assert in_force.revision == good
        with TestClient(hosted.app) as client:
            view = client.get("/api/host/settings").json()
        assert view["in_force"]["revision"] == good
        assert view["in_force"]["failed"]["revision"] == settings.revision()
    finally:
        hosted.close()
        opened.close()
