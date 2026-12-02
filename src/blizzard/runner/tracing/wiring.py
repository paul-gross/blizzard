"""The host telemetry area's registrations."""

from blizzard.foundation.registry.interface import Lifetime, Ref, Registry, ServiceAbsent, port
from blizzard.runner.tracing.bounded_export import BoundedTraceExporters
from blizzard.runner.tracing.internal.host_infrastructure import (
    HarnessSpanCounter as HarnessSpanCounter,
)
from blizzard.runner.tracing.internal.host_infrastructure import (
    LogBounds as LogBounds,
)
from blizzard.runner.tracing.internal.host_infrastructure import (
    MetricBounds as MetricBounds,
)
from blizzard.runner.tracing.internal.host_infrastructure import (
    SpanCounter as SpanCounter,
)
from blizzard.runner.tracing.internal.host_infrastructure import (
    harness_span_counter,
    log_bounds,
    metric_bounds,
    platform_tracing,
    received_export,
    receiver_tracing,
    span_counter,
    span_limiter,
    telemetry_receiver,
)
from blizzard.runner.tracing.internal.runner_export import RunnerTraceExportFactory, runner_trace_export
from blizzard.runner.tracing.internal.runner_tracing import (
    lease_trace_replay,
    lease_trace_sweep,
    rejected_tracing_announcement,
)
from blizzard.runner.tracing.receiving import TelemetryReceiver
from blizzard.runner.tracing.repository import IReadLeaseTraces, IWriteLeaseTraces
from blizzard.runner.tracing.runner_export import RunnerTraceOptions


def register_host_infrastructure(registry: Registry) -> None:
    registry.service(BoundedTraceExporters, lifetime=Lifetime.PROCESS)
    registry.service(RunnerTraceExportFactory, lifetime=Lifetime.PROCESS)
    register_runner_export(registry)
    registry.resource(platform_tracing, lifetime=Lifetime.PROCESS)
    registry.resource(received_export, lifetime=Lifetime.PROCESS)
    registry.factory(span_limiter, lifetime=Lifetime.PROCESS)
    registry.factory(span_counter, lifetime=Lifetime.PROCESS)
    registry.factory(harness_span_counter, lifetime=Lifetime.PROCESS)
    registry.factory(metric_bounds, lifetime=Lifetime.PROCESS)
    registry.factory(log_bounds, lifetime=Lifetime.PROCESS)
    registry.factory(receiver_tracing, lifetime=Lifetime.PROCESS)
    registry.factory(telemetry_receiver, lifetime=Lifetime.PROCESS)


def register_runner_export(registry: Registry) -> None:
    """Each runner child's trace export, built from its tracing options by the host's export factory."""
    registry.context(port(RunnerTraceOptions), lifetime=Lifetime.RUNNER)
    registry.resource(runner_trace_export, lifetime=Lifetime.RUNNER)


def register_runner_tracing(registry: Registry) -> None:
    """Each runner child's lease-trace sweep, absent while tracing is off, replay over its trace export, and its
    rejected-tracing announcement over its tracing settings."""
    registry.factory(lease_trace_sweep, lifetime=Lifetime.RUNNER)
    registry.factory(lease_trace_replay, lifetime=Lifetime.RUNNER)
    registry.factory(rejected_tracing_announcement, lifetime=Lifetime.RUNNER)


def register_runner_store_ports(
    registry: Registry,
    lease_traces: Ref[IWriteLeaseTraces],
) -> None:
    """Alias this area's runner ports onto the runner's adapters handed by the process root."""
    registry.alias(port(IReadLeaseTraces), lease_traces)
    registry.alias(port(IWriteLeaseTraces), lease_traces)


def borrowed_telemetry_receiver(receiver: TelemetryReceiver | None) -> TelemetryReceiver:
    """The worker telemetry receiver an app built without a host root is handed; absent without one."""
    if receiver is None:
        raise ServiceAbsent("telemetry receiver")
    return receiver


def register_borrowed(registry: Registry) -> None:
    """The worker telemetry receiver an app built without a host root is handed, absent without one."""
    registry.factory(borrowed_telemetry_receiver, lifetime=Lifetime.PROCESS)
