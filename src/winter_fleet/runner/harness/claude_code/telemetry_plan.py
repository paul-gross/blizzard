"""What the runner knows of Claude Code's own telemetry: the instrumentation scopes it exports under, the
``service.name`` its telemetry leaves the runner with, and the per-signal plan for pointing a worker's exporters
at the runner.

The plan and names types live in ``src/winter_fleet/runner/harness/harness_telemetry_plan.py``; the declaration
answers both through the seam. Name rules: ``src/winter_fleet/runner/harness/claude_code/telemetry.py``."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from winter_fleet.foundation.harness_telemetry_outcome import HarnessTelemetryOutcome
from winter_fleet.runner.harness.bundle import BundleSnapshot
from winter_fleet.runner.harness.claude_code.bundle import ClaudeCodeBundleDelivery
from winter_fleet.runner.harness.claude_code.section import ClaudeCodeSection
from winter_fleet.runner.harness.claude_code.telemetry import RUNNER_OWNED_NAMES, operator_configured
from winter_fleet.runner.harness.harness_telemetry_plan import HarnessTelemetryNames, HarnessTelemetryPlan
from winter_fleet.runner.harness.json_value import decode_json
from winter_fleet.runner.harness.telemetry_signals import TelemetrySignal, signal_exportable
from winter_fleet.runner.process.child_env import AllowlistedEnv

__all__ = ["CLAUDE_CODE_TELEMETRY_NAMES", "plan_harness_telemetry"]

CLAUDE_CODE_METRICS_SCOPE = "com.anthropic.claude_code"
CLAUDE_CODE_LOGS_SCOPE = "com.anthropic.claude_code.events"
CLAUDE_CODE_TRACING_SCOPE = "com.anthropic.claude_code.tracing"

#: ``service.name`` on Claude Code's telemetry unless ``worker_program_services`` maps its scope.
CLAUDE_CODE_SERVICE_NAME = "blizzard-claude-code"

CLAUDE_CODE_TELEMETRY_NAMES = HarnessTelemetryNames(
    traces_scope=CLAUDE_CODE_TRACING_SCOPE,
    metrics_scope=CLAUDE_CODE_METRICS_SCOPE,
    logs_scope=CLAUDE_CODE_LOGS_SCOPE,
    service_name=CLAUDE_CODE_SERVICE_NAME,
)


def plan_harness_telemetry(
    section: ClaudeCodeSection,
    *,
    worker_env: AllowlistedEnv,
    bundle: BundleSnapshot | None,
    runner_environ: Mapping[str, str],
    enabled: bool,
) -> HarnessTelemetryPlan:
    """The plan for a Claude Code worker spawned under ``section`` with ``worker_env``. ``enabled`` is
    ``[tracing] harness_telemetry`` together with platform tracing. The operator's destination is read from
    ``worker_env`` and from the ``env`` of the settings document the adapter passes. Every signal is off
    where the runner has no enabled Claude Code binding."""
    if not enabled or not section.enabled:
        return HarnessTelemetryPlan()
    spawn_env = {k: v for k, v in worker_env.variables.items() if k not in RUNNER_OWNED_NAMES}
    visible = {**spawn_env, **_settings_env(_effective_settings_path(section, bundle))}

    def outcome(signal: TelemetrySignal) -> HarnessTelemetryOutcome:
        if operator_configured(signal, visible):
            return HarnessTelemetryOutcome.OPERATOR_CONFIGURED
        if not signal_exportable(signal, runner_environ):
            return HarnessTelemetryOutcome.NO_RUNNER_DESTINATION
        return HarnessTelemetryOutcome.CAPTURED

    return HarnessTelemetryPlan(
        traces=outcome(TelemetrySignal.TRACES),
        metrics=outcome(TelemetrySignal.METRICS),
        logs=outcome(TelemetrySignal.LOGS),
    )


def _effective_settings_path(section: ClaudeCodeSection, bundle: BundleSnapshot | None) -> str | None:
    """The document the adapter passes as ``--settings``: the published bundle's composed one, else the runner's own."""
    delivery = ClaudeCodeBundleDelivery.of(bundle)
    if delivery is not None:
        return str(delivery.settings)
    return section.worker_settings_path


def _settings_env(path: str | None) -> dict[str, str]:
    """The string entries of the settings document's ``env``; empty when there is no readable document."""
    if not path:
        return {}
    try:
        document = decode_json(Path(path).read_text())
    except (OSError, ValueError):
        return {}
    env = document.get("env") if isinstance(document, dict) else None
    if not isinstance(env, dict):
        return {}
    return {str(k): v for k, v in env.items() if isinstance(v, str)}
