"""Helpers for the trace export sweep tests, shared with other test modules."""

from __future__ import annotations

from tests.support.scaffolding import (
    HubHarness,
    trace_sweep_of,
)
from tests.support.trace_hub import transitioned_and_stopped
from winter_fleet.hub.domain.graph.model import IReadGraphRepository
from winter_fleet.hub.domain.observability.tracing.sweep import TraceExportSweep


def trace_export_sweep(hub: HubHarness) -> TraceExportSweep:
    sweep = trace_sweep_of(hub)
    assert sweep is not None
    return sweep


def closed_pair(hub: HubHarness, ref: int = 1) -> tuple[str, str]:
    graph = hub.default_adapter(IReadGraphRepository).get_enabled_by_name("default-delivery")
    assert graph is not None
    return transitioned_and_stopped(hub, graph, ref)
