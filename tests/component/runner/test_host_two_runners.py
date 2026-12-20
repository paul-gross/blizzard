"""One host serving two runners (component tier): every runner's graph reads the host's one ``HostStores``, and each
runner's identity reaches telemetry explicitly — a worker export by the runner prefix it arrived under, a platform
span by the runner whose tracer opened it or its parent."""

from __future__ import annotations

import dataclasses
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter
from opentelemetry.sdk.metrics.export import MetricExporter, MetricExportResult, MetricsData, NumberDataPoint
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from tests.support import claude_code_telemetry
from tests.support.composed_host import build_host_process, config_of, host_get, host_runners, open_host, runner_get
from tests.support.host_files import host_config_of
from tests.support.loop_roots import loop_context_of, tracer_of
from tests.support.runner_fakes import REGISTERED_AT, FakeHub, migrated_store_at
from tests.support.runner_mint import new_mint
from winter_fleet.foundation.clock import SystemMonotonicClock
from winter_fleet.foundation.platform_tracing.handle import IPlatformTracing, build_platform_tracing
from winter_fleet.foundation.tokens import TokenHash
from winter_fleet.foundation.trace_ids import StepKey, trace_id
from winter_fleet.runner.api.wiring import HostRunnerRegistry
from winter_fleet.runner.app import build_hosted_app
from winter_fleet.runner.cli.runtime import (
    reconcile_host_scratch,
    reconcile_scratch_roots,
)
from winter_fleet.runner.composition import (
    HostProcess,
)
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.host_config import BuiltRunner, HostConfig
from winter_fleet.runner.host_layout import WORKER_SCRATCH_DIRNAME, HostLayout
from winter_fleet.runner.host_root import OpenedHost
from winter_fleet.runner.hosting.model import (
    RunnerProcess,
)
from winter_fleet.runner.hub.identity import RunnerIdentity
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.process.internal.worker_scratch_dirs import WorkerScratchDirs
from winter_fleet.runner.status.view import RunnerStatusService
from winter_fleet.runner.store.runner_bound import RunnerLeaseRecords
from winter_fleet.runner.stores import HostStores, IRunnerAudit, RunnerStores
from winter_fleet.runner.tracing.attributes import RUNNER_ID
from winter_fleet.runner.tracing.config import RunnerTracingConfig
from winter_fleet.runner.tracing.platform import (
    PLATFORM_INSTRUMENTATION_SCOPE,
    PLATFORM_INSTRUMENTATION_SCOPE_VERSION,
    host_stamp,
)
from winter_fleet.runner.tracing.received_export import IReceivedTelemetryExport, build_received_telemetry_export

_ENDPOINT = {"OTEL_EXPORTER_OTLP_ENDPOINT": "http://127.0.0.1:4318"}
_RUNNERS = ("rn_000a", "rn_000b")
_PROTOBUF = {"Content-Type": "application/x-protobuf"}


class _CapturingMetricExporter(MetricExporter):
    def __init__(self) -> None:
        super().__init__()
        self.exported: list[MetricsData] = []

    def export(self, metrics_data: MetricsData, timeout_millis: float = 10_000, **kwargs: object) -> MetricExportResult:
        self.exported.append(metrics_data)
        return MetricExportResult.SUCCESS

    def force_flush(self, timeout_millis: float = 10_000) -> bool:
        return True

    def shutdown(self, timeout_millis: float = 30_000, **kwargs: object) -> None:
        return None

    def points(self) -> list[NumberDataPoint]:
        return [
            point
            for data in self.exported
            for resource_metrics in data.resource_metrics
            for scope_metrics in resource_metrics.scope_metrics
            for metric in scope_metrics.metrics
            for point in metric.data.data_points
            if isinstance(point, NumberDataPoint)
        ]


@dataclasses.dataclass
class _Exports:
    spans: InMemorySpanExporter = dataclasses.field(default_factory=InMemorySpanExporter)
    metrics: _CapturingMetricExporter = dataclasses.field(default_factory=_CapturingMetricExporter)
    logs: InMemoryLogRecordExporter = dataclasses.field(default_factory=InMemoryLogRecordExporter)


def _host(tmp_path: Path, exports: _Exports) -> HostProcess:
    host, runners, options = _parts(tmp_path, exports)
    return build_host_process(host, runners, **options)


def _opened(tmp_path: Path, exports: _Exports) -> OpenedHost:
    host, runners, options = _parts(tmp_path, exports)
    return open_host(host, runners, **options)


def _parts(tmp_path: Path, exports: _Exports) -> tuple[HostConfig, list[BuiltRunner], dict[str, Any]]:
    config = RunnerConfig(
        root=tmp_path,
        db_url=HostLayout(tmp_path).default_db_url,
        hub_url="http://127.0.0.1:9",
        tracing=RunnerTracingConfig(platform=True, platform_sample_ratio=1.0, harness_telemetry=True),
    )
    config.data_dir.mkdir(parents=True, exist_ok=True)
    migrated_store_at(config.db_url)
    resource = {"service.name": "blizzard-runner"}
    runners = [BuiltRunner(rid, dataclasses.replace(config, runner_id=rid)) for rid in _RUNNERS]
    return (
        host_config_of(config),
        runners,
        {
            "platform_tracing": build_platform_tracing(
                config.tracing,
                _ENDPOINT,
                resource=resource,
                scope=PLATFORM_INSTRUMENTATION_SCOPE,
                scope_version=PLATFORM_INSTRUMENTATION_SCOPE_VERSION,
                stamp=host_stamp(),
                exporter=exports.spans,
            ),
            "received_telemetry": build_received_telemetry_export(
                config.tracing,
                _ENDPOINT,
                resource=resource,
                monotonic_clock=SystemMonotonicClock(),
                metric_exporter=exports.metrics,
                log_exporter=exports.logs,
            ),
        },
    )


def _register_with_a_lease(runner: RunnerProcess) -> None:
    """``runner`` as registered, holding one open lease whose worker presents the runner's id as its token."""
    identity = RunnerIdentity(runner.runner_id, f"name-{runner.runner_id}", REGISTERED_AT)
    runner_get(runner, RunnerStores).identity.record_runner_identity(identity)
    runner.identity.hold(identity)
    runner_get(runner, RunnerStores).lease_record.record_mint(
        new_mint(
            NewLease(
                lease_id=f"lease_{runner.runner_id}",
                chunk_id=f"ch_{runner.runner_id}",
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
                epoch=1,
                retries_max=2,
                created_at=REGISTERED_AT,
            )
        )
    )
    runner_get(runner, RunnerStores).tokens.record_lease_token(
        f"lease_{runner.runner_id}", TokenHash(runner.runner_id).hex, REGISTERED_AT
    )


def _traces_body(runner_id: str) -> bytes:
    """The recorded harness trace export, re-rooted on ``runner_id``'s lease's own trace."""
    message = ExportTraceServiceRequest()
    message.ParseFromString(claude_code_telemetry.protobuf_body("traces"))
    for resource in message.resource_spans:
        for scope_spans in resource.scope_spans:
            for span in scope_spans.spans:
                span.trace_id = trace_id(StepKey.attempt(f"ch_{runner_id}", 1)).to_bytes(16, "big")
    return message.SerializeToString()


def _stamp(span: ReadableSpan) -> object:
    return (span.attributes or {}).get(RUNNER_ID)


def test_every_runners_graph_reads_the_hosts_one_host_stores(tmp_path: Path) -> None:
    opened = _opened(tmp_path, _Exports())
    host = opened.host
    hosted = build_hosted_app(config_of(host_runners(host)[0]), opened)
    try:
        for runner in host_runners(host):
            assert not hasattr(runner, "host_stores")
            ctx = loop_context_of(runner, config_of(runner), FakeHub())
            assert ctx.host_stores is host_get(host, HostStores)
        assert [resume.daemon_liveness for resume in hosted.resumes] == [
            host_get(host, HostStores).daemon_liveness
        ] * len(_RUNNERS)
        for served in hosted.app.state.host_resolver.get(HostRunnerRegistry).served:
            assert served.child is not None
            status = served.child.resolver.get(RunnerStatusService)
            assert status._daemon_liveness is host_get(host, HostStores).daemon_liveness
    finally:
        hosted.close()
        opened.close()


def test_each_runners_worker_exports_and_platform_spans_carry_that_runners_identity(tmp_path: Path) -> None:
    exports = _Exports()
    opened = _opened(tmp_path, exports)
    host = opened.host
    hosted = build_hosted_app(config_of(host_runners(host)[0]), opened)
    try:
        for runner in host_runners(host):
            _register_with_a_lease(runner)
        with TestClient(hosted.app) as client:
            for runner_id in _RUNNERS:
                headers = {**_PROTOBUF, "X-Blizzard-Lease-Token": runner_id}
                for signal, body in (
                    ("traces", _traces_body(runner_id)),
                    ("metrics", claude_code_telemetry.protobuf_body("metrics")),
                    ("logs", claude_code_telemetry.protobuf_body("logs")),
                ):
                    response = client.post(f"/runners/{runner_id}/v1/{signal}", content=body, headers=headers)
                    assert response.status_code == 200, (runner_id, signal, response.text)
        for runner in host_runners(host):
            with (
                tracer_of(runner).root(f"tick {runner.runner_id}"),
                host_get(host, IPlatformTracing).tracer.child(f"step {runner.runner_id}"),
            ):
                pass
        with host_get(host, IPlatformTracing).tracer.root("host-tick"):
            pass
        host_get(host, IReceivedTelemetryExport).shutdown(5.0)
        host_get(host, IPlatformTracing).shutdown(5.0)
        spans = list(exports.spans.get_finished_spans())

        worker = [span for span in spans if span.resource.attributes.get("service.name") != "blizzard-runner"]
        assert worker and {_stamp(span) for span in worker} == set(_RUNNERS)
        for runner_id in _RUNNERS:
            own_trace = trace_id(StepKey.attempt(f"ch_{runner_id}", 1))
            assert {_stamp(span) for span in worker if span.context and span.context.trace_id == own_trace} == {
                runner_id
            }
        by_point = Counter((point.attributes or {}).get(RUNNER_ID) for point in exports.metrics.points())
        by_record = Counter(
            (record.log_record.attributes or {}).get(RUNNER_ID) for record in exports.logs.get_finished_logs()
        )
        for stamped in (by_point, by_record):
            assert set(stamped) == set(_RUNNERS) and stamped[_RUNNERS[0]] == stamped[_RUNNERS[1]] > 0

        for runner_id in _RUNNERS:
            assert [_stamp(span) for span in spans if span.name in (f"tick {runner_id}", f"step {runner_id}")] == [
                runner_id
            ] * 2
        assert [_stamp(span) for span in spans if span.name == "host-tick"] == [None]
    finally:
        hosted.close()
        opened.close()


def test_one_runners_start_sweep_leaves_the_other_runners_live_scratch(tmp_path: Path) -> None:
    host = _host(tmp_path, _Exports())
    try:
        first, second = host_runners(host)
        first_ctx = loop_context_of(first, config_of(first), FakeHub())
        live = Path(
            first_ctx.worker_scratch.ensure("lease_live_on_first")
        )  # a lease only the first runner's store holds

        reconcile_scratch_roots(
            tmp_path,
            config_of(first).root / WORKER_SCRATCH_DIRNAME,
            {second.runner_id: runner_get(second, RunnerStores).lease_record},
            scratch_factory=WorkerScratchDirs,
        )

        assert live.is_dir()
    finally:
        host.close()


def test_a_pre_upgrade_flat_entry_is_removed_only_when_the_sweeping_runner_holds_its_closed_lease(
    tmp_path: Path,
) -> None:
    host = _host(tmp_path, _Exports())
    try:
        first = host_runners(host)[0]
        flat = tmp_path / "worker-tmp"
        flat.mkdir(exist_ok=True)
        (flat / "lease_never_held").mkdir()
        (flat / "lease_closed_here").mkdir()
        runner_get(first, RunnerStores).lease_record.record_mint(
            new_mint(
                NewLease(
                    lease_id="lease_closed_here",
                    chunk_id="ch_1",
                    graph_id="gr_1",
                    node_id="nd_build",
                    node_name="build",
                    epoch=1,
                    retries_max=2,
                    created_at=REGISTERED_AT,
                )
            )
        )
        runner_get(first, RunnerStores).lease_record.record_closure(
            lease_id="lease_closed_here", chunk_id="ch_1", node_id="nd_build", reason="done", closed_at=REGISTERED_AT
        )

        second = host_runners(host)[1]
        scratch_root = config_of(first).root / WORKER_SCRATCH_DIRNAME
        reconcile_scratch_roots(
            tmp_path,
            scratch_root,
            {second.runner_id: runner_get(second, RunnerStores).lease_record},
            scratch_factory=WorkerScratchDirs,
        )
        assert (flat / "lease_closed_here").is_dir()
        reconcile_scratch_roots(
            tmp_path,
            scratch_root,
            {first.runner_id: runner_get(first, RunnerStores).lease_record},
            scratch_factory=WorkerScratchDirs,
        )

        assert (flat / "lease_never_held").is_dir()
        assert not (flat / "lease_closed_here").exists()
    finally:
        host.close()


def test_runner_does_not_adopt_or_remove_another_runners_flat_legacy_payload(tmp_path: Path) -> None:
    host = _host(tmp_path, _Exports())
    try:
        first, second = host_runners(host)
        _register_with_a_lease(first)
        lease = f"lease_{first.runner_id}"
        flat = tmp_path / "worker-tmp" / lease
        flat.mkdir(parents=True)
        (flat / "sentinel").write_text("first")
        first_scratch = loop_context_of(first, config_of(first), FakeHub()).worker_scratch
        second_scratch = loop_context_of(second, config_of(second), FakeHub()).worker_scratch
        assert first_scratch.ensure(lease) == str(flat)
        assert second_scratch.ensure(lease) != str(flat)
        second_scratch.remove(lease)
        assert (flat / "sentinel").read_text() == "first"
    finally:
        host.close()


def test_root_change_checks_every_runners_scoped_active_leases(tmp_path: Path) -> None:
    host = _host(tmp_path, _Exports())
    try:
        first, second = host_runners(host)
        repositories = {
            runner.runner_id: runner_get(runner, RunnerStores).lease_record for runner in host_runners(host)
        }
        old, new = tmp_path / "old", tmp_path / "new"
        reconcile_scratch_roots(tmp_path, old, repositories, scratch_factory=WorkerScratchDirs)
        runner_get(second, RunnerStores).lease_record.record_mint(
            new_mint(
                NewLease(
                    lease_id="lease_active_second",
                    chunk_id="ch_1",
                    graph_id="gr_1",
                    node_id="nd_build",
                    node_name="build",
                    epoch=1,
                    retries_max=2,
                    created_at=REGISTERED_AT,
                )
            )
        )
        assert not runner_get(first, RunnerStores).lease_record.list_active_leases()
        with pytest.raises(RuntimeError, match="drain leases"):
            reconcile_scratch_roots(tmp_path, new, repositories, scratch_factory=WorkerScratchDirs)
        runner_get(second, RunnerStores).lease_record.record_closure(
            lease_id="lease_active_second", chunk_id="ch_1", node_id="nd_build", reason="done", closed_at=REGISTERED_AT
        )
        reconcile_scratch_roots(tmp_path, new, repositories, scratch_factory=WorkerScratchDirs)
    finally:
        host.close()


def _reconcile_scratch(host: HostProcess, config: RunnerConfig, runner_ids: list[str]) -> None:
    audit, lease_records = host_get(host, IRunnerAudit), host_get(host, RunnerLeaseRecords)
    reconcile_host_scratch(config, runner_ids, audit=audit, lease_records=lease_records)


def test_root_change_checks_stored_runner_removed_from_config(tmp_path: Path) -> None:
    host = _host(tmp_path, _Exports())
    try:
        first, removed = host_runners(host)
        old, new = tmp_path / "old", tmp_path / "new"
        old_config = dataclasses.replace(config_of(first), worker_scratch_root=old)
        _reconcile_scratch(host, old_config, [first.runner_id])
        _register_with_a_lease(removed)
        new_config = dataclasses.replace(config_of(first), worker_scratch_root=new)
        with pytest.raises(RuntimeError, match="drain leases"):
            _reconcile_scratch(host, new_config, [first.runner_id])
        runner_get(removed, RunnerStores).lease_record.record_closure(
            lease_id=f"lease_{removed.runner_id}",
            chunk_id=f"ch_{removed.runner_id}",
            node_id="nd_build",
            reason="done",
            closed_at=REGISTERED_AT,
        )
        _reconcile_scratch(host, new_config, [first.runner_id])
    finally:
        host.close()


def test_root_change_refuses_real_cleanup_failure(tmp_path: Path) -> None:
    host = _host(tmp_path, _Exports())
    try:
        repositories = {
            runner.runner_id: runner_get(runner, RunnerStores).lease_record for runner in host_runners(host)
        }
        old, new = tmp_path / "old", tmp_path / "new"
        reconcile_scratch_roots(tmp_path, old, repositories, scratch_factory=WorkerScratchDirs)
        payload = Path(WorkerScratchDirs(str(old), host_runners(host)[0].runner_id).ensure("lease_1111WXYZ"))
        (payload / "file").write_text("data")
        payload.chmod(0o500)
        try:
            with pytest.raises(PermissionError):
                reconcile_scratch_roots(tmp_path, new, repositories, scratch_factory=WorkerScratchDirs)
            assert (tmp_path / "data" / "worker-scratch-root").read_text() == str(old)
            assert (payload / "file").exists()
        finally:
            payload.chmod(0o700)
        reconcile_scratch_roots(tmp_path, new, repositories, scratch_factory=WorkerScratchDirs)
        assert not payload.exists()
    finally:
        host.close()
