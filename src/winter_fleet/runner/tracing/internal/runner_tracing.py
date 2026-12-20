"""A runner's lease-trace sweep and replay over its trace export."""

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.trace_export.settings import TracingSettings
from winter_fleet.runner.hub.identity import ICurrentRunnerIdentity
from winter_fleet.runner.hub.outbound_buffer import IWriteOutboundRepository
from winter_fleet.runner.tracing.replay import LeaseTraceReplay, ReplayTracingConfig
from winter_fleet.runner.tracing.repository import IReadLeaseTraces, IWriteLeaseTraces
from winter_fleet.runner.tracing.runner_export import RunnerTraceExport
from winter_fleet.runner.tracing.sweep import LeaseTraceSweep, RejectedTracingAnnouncement


def lease_trace_sweep(
    trace: RunnerTraceExport,
    leases: IWriteLeaseTraces,
    outbound: IWriteOutboundRepository,
    identity: ICurrentRunnerIdentity,
    clock: IClock,
) -> LeaseTraceSweep | None:
    """The sweep over ``trace``'s exporter; ``None`` when tracing is off."""
    if trace.exporter is None:
        return None
    return LeaseTraceSweep(leases=leases, outbound=outbound, exporter=trace.exporter, identity=identity, clock=clock)


def lease_trace_replay(
    trace: RunnerTraceExport,
    leases: IReadLeaseTraces,
    identity: ICurrentRunnerIdentity,
    clock: IClock,
    config: ReplayTracingConfig,
) -> LeaseTraceReplay:
    return LeaseTraceReplay(
        leases=leases, exporter=trace.exporter, identity=identity, clock=clock, config=config.current
    )


def rejected_tracing_announcement(
    settings: TracingSettings, outbound: IWriteOutboundRepository, clock: IClock
) -> RejectedTracingAnnouncement:
    return RejectedTracingAnnouncement(settings, outbound, clock)
