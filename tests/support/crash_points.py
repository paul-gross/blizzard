"""Crash-point discovery, test-side (``bzh:crash-point-registry``).

No operator-facing surface enumerates crash points — not the CLI tree, not
``contracts/cli/``, not any HTTP route — so the instrumented-module roster and the
import-and-enumerate step that walks it belong to the tests that are its only callers,
not to the production registry itself."""

from __future__ import annotations

import importlib

from blizzard.foundation.crash import CrashPoint

#: The modules that declare crash points; importing them populates the registry.
_INSTRUMENTED_MODULES = (
    "blizzard.runner.loop.steps",
    "blizzard.runner.lifecycle.spawn",
    "blizzard.runner.lifecycle.shell_crash",
    "blizzard.runner.harness.opencode_v2.drive",
    "blizzard.runner.lifecycle.attempt",
    "blizzard.runner.lifecycle.judgement.judgement",
    "blizzard.runner.lifecycle.drain",
    "blizzard.runner.transcripts.transcript_drain",
    "blizzard.runner.lifecycle.claim",
    "blizzard.runner.lifecycle.dormant",
    "blizzard.runner.lifecycle.restart_resume",
    "blizzard.runner.lifecycle.reap",
    "blizzard.runner.operator.attachments",
    "blizzard.runner.lifecycle.takeover",
    "blizzard.runner.lifecycle.judgement.git_commit_declaration",
    "blizzard.runner.tracing.sweep",
    "blizzard.runner.lifecycle.host_lane_drain",
    "blizzard.runner.transfer.ingest",
    "blizzard.runner.hosting.service",
    "blizzard.runner.throttle.release",
    "blizzard.hub.delivery.flow_driver",
    "blizzard.hub.delivery.flow_turn",
    "blizzard.hub.delivery.action_pass",
    "blizzard.hub.delivery.actions.landing.fast_forward",
    "blizzard.hub.delivery.actions.landing.park",
    "blizzard.hub.delivery.actions.landing.merge_on_checks",
    "blizzard.hub.domain.execution.claim",
    "blizzard.hub.domain.execution.apply",
    "blizzard.hub.domain.work_items.closure",
    "blizzard.hub.domain.observability.tracing.sweep",
    "blizzard.hub.domain.observability.egress.sweep",
    "blizzard.hub.domain.tenancy.teardown",
)


def discover_crash_points() -> list[CrashPoint]:
    """Import the instrumented modules, then return every registered crash point."""
    for module in _INSTRUMENTED_MODULES:
        importlib.import_module(module)
    return CrashPoint.all()
