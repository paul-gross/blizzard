"""Lease-trace enablement at the runner's composition root (component tier) — OpenTelemetry's own
variables decide whether a sweep is built, and ``runner tick`` never drives one."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest

from tests.support.runner_fakes import (
    FIXTURE_RUNNER_ID,
    REGISTERED_AT,
    SqlAlchemyRunnerStore,
    make_store,
    migrated_store_at,
)
from tests.support.runner_trace_leases import closed_lease
from tests.support.scaffolding import InMemoryTraceExporter
from tests.support.standalone import open_standalone_of, standalone_child, standalone_runner
from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.fact_kinds import EVENT_RECORDED
from winter_fleet.foundation.trace_export.settings import TracingSettings
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.host_config import BuiltRunner
from winter_fleet.runner.host_layout import HostLayout
from winter_fleet.runner.hub.identity import RunnerIdentity
from winter_fleet.runner.loop_wiring import tick_once
from winter_fleet.runner.tracing.config import RunnerTracingConfig
from winter_fleet.runner.tracing.replay import LeaseTraceReplay
from winter_fleet.runner.tracing.runner_export import RunnerTraceExport
from winter_fleet.runner.tracing.sweep import LeaseTraceSweep, RejectedTracingAnnouncement

_ENDPOINT = {"OTEL_EXPORTER_OTLP_ENDPOINT": "http://127.0.0.1:4318"}


def _config(tmp_path: Path) -> tuple[RunnerConfig, SqlAlchemyRunnerStore]:
    config = RunnerConfig(
        root=tmp_path,
        db_url=HostLayout(tmp_path).default_db_url,
        hub_url="http://127.0.0.1:9",
        tracing=RunnerTracingConfig(settle_seconds=0),
    )
    config.data_dir.mkdir(parents=True, exist_ok=True)
    migrated_store_at(config.db_url)
    store = make_store(config.db_url)
    # Registered, as a running host is — the process graph binds its store to the identity row it reads at boot.
    store.record_runner_identity(RunnerIdentity(FIXTURE_RUNNER_ID, "runner-local", REGISTERED_AT))
    return config, store


def _cursor_rows(store: SqlAlchemyRunnerStore) -> int:
    with store.engine.connect() as conn:
        return conn.exec_driver_sql("SELECT count(*) FROM trace_cursor").scalar_one()


def _events(store: SqlAlchemyRunnerStore) -> list[dict[str, object]]:
    return [json.loads(f.payload) for f in store.pending_outbound() if f.kind == EVENT_RECORDED]


def test_no_endpoint_builds_no_sweep_and_writes_no_cursor_row(tmp_path: Path) -> None:
    config, store = _config(tmp_path)
    with standalone_child(
        config, environ={}, trace_exporter=InMemoryTraceExporter(), runner_id=FIXTURE_RUNNER_ID
    ) as child:
        assert child.resolver.get(TracingSettings).state == "disabled"
        assert child.resolver.get(LeaseTraceSweep | None) is None
        child.resolver.get(RejectedTracingAnnouncement).announce()
        assert _cursor_rows(store) == 0
        assert _events(store) == []


def test_grpc_is_rejected_and_announced_once_with_no_sweep(tmp_path: Path) -> None:
    config, store = _config(tmp_path)
    environ = {**_ENDPOINT, "OTEL_EXPORTER_OTLP_PROTOCOL": "grpc"}
    with standalone_child(
        config, environ=environ, trace_exporter=InMemoryTraceExporter(), runner_id=FIXTURE_RUNNER_ID
    ) as child:
        assert child.resolver.get(TracingSettings).state == "rejected"
        assert child.resolver.get(LeaseTraceSweep | None) is None
        child.resolver.get(RejectedTracingAnnouncement).announce()
        events = _events(store)
        assert [e["kind"] for e in events] == ["trace-config-rejected"]
        assert events[0]["detail"] == {"setting": "OTEL_EXPORTER_OTLP_PROTOCOL", "value": "grpc"}
        assert _cursor_rows(store) == 0


def test_an_endpoint_builds_a_sweep_over_the_injected_exporter(tmp_path: Path) -> None:
    config, store = _config(tmp_path)
    exporter = InMemoryTraceExporter()
    graph = standalone_runner(config, environ=_ENDPOINT, trace_exporter=exporter, runner_id=FIXTURE_RUNNER_ID)
    try:
        assert graph.get(TracingSettings).state == "enabled"
        sweep = graph.child.resolver.get(LeaseTraceSweep | None)
        assert isinstance(sweep, LeaseTraceSweep)
        sweep.sweep(graph.get(BuiltRunner).config.tracing)  # the first pass opens the cursor at now
        now = graph.host_get(IClock).now()
        closed_lease(store, "lease-01", opened=now - timedelta(minutes=1), closed=now)
        sweep.sweep(graph.get(BuiltRunner).config.tracing)
        assert len(exporter.batches) == 1
        assert _cursor_rows(store) == 2
    finally:
        graph.close()


def test_an_endpoint_without_an_injected_exporter_binds_otlp(tmp_path: Path) -> None:
    config, _ = _config(tmp_path)
    graph = standalone_runner(config, environ=_ENDPOINT, runner_id=FIXTURE_RUNNER_ID)
    try:
        assert isinstance(graph.child.resolver.get(LeaseTraceSweep | None), LeaseTraceSweep)
    finally:
        graph.close()


@pytest.mark.parametrize(("enabled", "injected"), [(False, False), (True, False), (True, True)])
def test_runner_uses_its_registered_trace_binding(tmp_path: Path, enabled: bool, injected: bool) -> None:
    config, _ = _config(tmp_path)
    opened = open_standalone_of(
        config,
        runner_id=FIXTURE_RUNNER_ID,
        environ=_ENDPOINT if enabled else {},
        trace_exporter=InMemoryTraceExporter() if injected else None,
    )
    try:
        (child,) = opened.children
        trace = child.resolver.get(RunnerTraceExport)
        assert (trace.exporter is not None) is enabled
        sweep = child.resolver.get(LeaseTraceSweep | None)
        assert (sweep is not None) is enabled
        # The sweep and replay hold their exporter privately; reading it is the only way to see it is the child's.
        assert sweep is None or sweep._exporter is trace.exporter
        assert child.resolver.get(LeaseTraceReplay)._exporter is trace.exporter  # pyright: ignore[reportPrivateUsage]
    finally:
        opened.close()


def test_runner_tick_never_drives_the_sweep(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config, store = _config(tmp_path)
    exporter = InMemoryTraceExporter()

    with standalone_child(config, runner_id=FIXTURE_RUNNER_ID, environ=_ENDPOINT, trace_exporter=exporter) as child:
        assert child.resolver.get(LeaseTraceSweep | None) is not None
        tick_once(child)

    assert exporter.attempts == 0
    assert _cursor_rows(store) == 0
    assert _events(store) == []
