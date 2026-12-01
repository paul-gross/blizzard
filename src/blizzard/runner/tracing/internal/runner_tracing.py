"""A runner's lease-trace sweep and replay over its trace export."""

from blizzard.foundation.clock import IClock
from blizzard.foundation.trace_export.settings import TracingSettings
from blizzard.runner.hub.identity import ICurrentRunnerIdentity
from blizzard.runner.hub.outbound_buffer import IWriteOutboundRepository
from blizzard.runner.tracing.replay import LeaseTraceReplay, ReplayTracingConfig
from blizzard.runner.tracing.repository import IReadLeaseTraces, IWriteLeaseTraces
from blizzard.runner.tracing.runner_export import RunnerTraceExport
from blizzard.runner.tracing.sweep import LeaseTraceSweep, RejectedTracingAnnouncement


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
