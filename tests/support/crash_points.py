"""Crash-point discovery, test-side (``bzh:crash-point-registry``).

No operator-facing surface enumerates crash points — not the CLI tree, not
``contracts/cli/``, not any HTTP route — so the instrumented-module roster and the
import-and-enumerate step that walks it belong to the tests that are its only callers,
not to the production registry itself."""

from __future__ import annotations

import importlib

from winter_fleet.foundation.crash import CrashPoint

#: The modules that declare crash points; importing them populates the registry.
_INSTRUMENTED_MODULES = (
    "winter_fleet.runner.loop.steps",
    "winter_fleet.runner.lifecycle.spawn",
    "winter_fleet.runner.lifecycle.shell_crash",
    "winter_fleet.runner.harness.opencode_v2.drive",
    "winter_fleet.runner.lifecycle.attempt",
    "winter_fleet.runner.lifecycle.judgement.judgement",
    "winter_fleet.runner.lifecycle.drain",
    "winter_fleet.runner.transcripts.transcript_drain",
    "winter_fleet.runner.lifecycle.claim",
    "winter_fleet.runner.lifecycle.dormant",
    "winter_fleet.runner.lifecycle.restart_resume",
    "winter_fleet.runner.lifecycle.reap",
    "winter_fleet.runner.operator.attachments",
    "winter_fleet.runner.lifecycle.takeover",
    "winter_fleet.runner.lifecycle.judgement.git_commit_declaration",
    "winter_fleet.runner.tracing.sweep",
    "winter_fleet.runner.lifecycle.host_lane_drain",
    "winter_fleet.runner.transfer.ingest",
    "winter_fleet.runner.hosting.service",
    "winter_fleet.runner.throttle.release",
    "winter_fleet.hub.delivery.flow_driver",
    "winter_fleet.hub.delivery.flow_turn",
    "winter_fleet.hub.delivery.action_pass",
    "winter_fleet.hub.delivery.actions.landing.fast_forward",
    "winter_fleet.hub.delivery.actions.landing.park",
    "winter_fleet.hub.delivery.actions.landing.merge_on_checks",
    "winter_fleet.hub.domain.execution.claim",
    "winter_fleet.hub.domain.execution.apply",
    "winter_fleet.hub.domain.work_items.closure",
    "winter_fleet.hub.domain.observability.tracing.sweep",
    "winter_fleet.hub.domain.observability.egress.sweep",
    "winter_fleet.hub.domain.tenancy.teardown",
)


def discover_crash_points() -> list[CrashPoint]:
    """Import the instrumented modules, then return every registered crash point."""
    for module in _INSTRUMENTED_MODULES:
        importlib.import_module(module)
    return CrashPoint.all()
