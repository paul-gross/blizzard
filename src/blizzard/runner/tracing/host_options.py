"""Borrowed host tracing options."""

from collections.abc import Mapping
from dataclasses import dataclass

from blizzard.foundation.platform_tracing.handle import IPlatformTracing
from blizzard.foundation.roles import adapter_model
from blizzard.runner.harness.harness_telemetry_plan import HarnessTelemetryNames
from blizzard.runner.tracing.config import RunnerTracingConfig
from blizzard.runner.tracing.received_export import IReceivedTelemetryExport


@adapter_model
@dataclass(frozen=True)
class HostTracingOptions:
    config: RunnerTracingConfig
    environ: Mapping[str, str]
    telemetry_names: tuple[HarnessTelemetryNames, ...]
    trace_platform: bool = False


@dataclass(frozen=True)
class LentPlatformTracing:
    """The platform tracing handle a caller lends the host when it does not trace the platform itself, if any."""

    handle: IPlatformTracing | None = None


@dataclass(frozen=True)
class LentReceivedTelemetry:
    """The received-telemetry export a caller lends the host when it does not trace the platform itself, if any."""

    export: IReceivedTelemetryExport | None = None
