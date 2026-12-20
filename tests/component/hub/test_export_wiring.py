"""The trace and egress exports as the hub container holds them: the roster sweeps and the routes serve the process's
one instance of each, every trace and egress port is its store's instance, a tenant's step facts are hydrated only
through the tenant accessor the root binds, and the container closes neither the writers nor the lent exporter
(component tier)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.support.scaffolding import (
    TEST_HUB_ACTIONS,
    HubHarness,
    InMemoryTraceExporter,
    build_hub,
    close_tenant,
    default_tenant,
)
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.platform_tracing.handle import DisabledPlatformTracing
from winter_fleet.foundation.registry.scopes import ScopeValues
from winter_fleet.foundation.trace_export.config import TracingConfig
from winter_fleet.hub.composition import connections_for_engine
from winter_fleet.hub.config import HubConfig
from winter_fleet.hub.domain.observability.egress.backfill import EgressBackfill
from winter_fleet.hub.domain.observability.egress.boot import EgressPathKey
from winter_fleet.hub.domain.observability.egress.config import EgressConfig
from winter_fleet.hub.domain.observability.egress.ports import IEgressWriter
from winter_fleet.hub.domain.observability.egress.repository import IReadEgress, IReadEgressEvents, IWriteEgressCursor
from winter_fleet.hub.domain.observability.egress.reset import EgressReset
from winter_fleet.hub.domain.observability.egress.status import EgressStatusReader
from winter_fleet.hub.domain.observability.egress.sweep import EgressSweep
from winter_fleet.hub.domain.observability.hub_events import HubEventLogService
from winter_fleet.hub.domain.observability.tracing.replay import TraceReplay
from winter_fleet.hub.domain.observability.tracing.repository import (
    IReadTraceStatus,
    IReadTraceSteps,
    IWriteTraceCursor,
    StepHydration,
    StepHydrations,
)
from winter_fleet.hub.domain.observability.tracing.status import TraceStatusReader
from winter_fleet.hub.domain.observability.tracing.sweep import TraceExportSweep
from winter_fleet.hub.domain.sweeps.names import SweepName
from winter_fleet.hub.domain.sweeps.roster import SweepRoster
from winter_fleet.hub.egress.factory import BackfillWriters, ConfiguredWriter, egress_boot
from winter_fleet.hub.open_tenants import OpenTenants
from winter_fleet.hub.process_root import open_store_backed
from winter_fleet.hub.store.internal.egress_store import EgressStore
from winter_fleet.hub.store.internal.hub_scoped_reads import HubScopedReads
from winter_fleet.hub.store.internal.trace_store import TraceStore
from winter_fleet.hub.tenancy import StoreScope, TenantClosed, UnknownTenant

# The services hold what they were built over privately; reading it is the only way to see it is shared.
# pyright: reportPrivateUsage=false

#: The services every export-wired hub serves from its process scope, its sweeps aside.
_SERVED: tuple[type[object], ...] = (TraceStatusReader, TraceReplay, EgressStatusReader, EgressReset, EgressBackfill)


def _exporting(tmp_path: Path, exporter: InMemoryTraceExporter) -> HubHarness:
    return build_hub(
        tmp_path,
        trace_exporter=exporter,
        tracing=TracingConfig(settle_seconds=0),
        egress=EgressConfig(directory=tmp_path / "out", settle_seconds=0),
        egress_path_key=b"k" * 32,
    )


def test_the_roster_and_the_routes_serve_the_containers_export_instances(tmp_path: Path) -> None:
    exporter = InMemoryTraceExporter()
    hub = _exporting(tmp_path, exporter)
    process = hub.process.resolver
    trace_sweep = process.get(TraceExportSweep | None)
    egress_sweep = process.get(EgressSweep | None)
    assert isinstance(trace_sweep, TraceExportSweep) and isinstance(egress_sweep, EgressSweep)

    roster = hub.resolve_hub(SweepRoster)._every_tenant
    assert roster[SweepName.TRACE_EXPORT] is trace_sweep is process.get(TraceExportSweep)
    assert roster[SweepName.EGRESS] is egress_sweep is process.get(EgressSweep)

    request = hub.process.tenants.request(StoreScope(default_tenant(hub.engine)), ScopeValues())
    try:
        assert [key.__qualname__ for key in _SERVED if request.resolver.get(key) is not process.get(key)] == []
    finally:
        request.close()

    trace = process.get(TraceStore)
    egress = process.get(EgressStore)
    assert process.get(IReadTraceSteps) is process.get(IReadTraceStatus) is process.get(IWriteTraceCursor) is trace
    assert process.get(IReadEgress) is process.get(IWriteEgressCursor) is egress
    assert process.get(IReadEgressEvents) is hub.resolve_hub(HubScopedReads).corpus
    event_log = process.get(HubEventLogService)
    assert trace_sweep._steps is trace and trace_sweep._exporter is exporter and trace_sweep._events is event_log
    assert process.get(TraceReplay)._exporter is exporter
    assert egress_sweep._steps is trace and egress_sweep._egress is egress
    assert egress_sweep._writer is process.get(IEgressWriter) and egress_sweep._events is event_log
    assert egress_sweep._writer_for == process.get(ConfiguredWriter).for_config
    assert process.get(EgressBackfill)._writer_for is process.get(BackfillWriters)


def test_with_both_exports_off_neither_sweep_is_built_and_the_services_still_answer(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    process = hub.process.resolver

    assert process.get(TraceExportSweep | None) is None
    assert process.get(EgressSweep | None) is None
    names = hub.resolve_hub(SweepRoster).names()
    assert SweepName.TRACE_EXPORT not in names and SweepName.EGRESS not in names
    assert process.get(TraceReplay)._exporter is None
    assert process.get(EgressBackfill)._writer_for is None
    assert not process.get(EgressReset)._active


def test_step_facts_are_hydrated_through_the_tenant_accessor_and_a_closed_tenant_refuses(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    process = hub.process
    hydrations = process.resolver.get(StepHydrations)
    tenant = default_tenant(hub.engine)

    assert process.resolver.get(TraceStore)._hydration is hydrations
    assert hydrations(tenant) is process.tenants.resolve(StoreScope(tenant), StepHydration)

    close_tenant(hub.engine, tenant)
    hub.resolve_hub(OpenTenants).refresh()
    process.tenants.evict(tenant)
    with pytest.raises((TenantClosed, UnknownTenant)):
        hydrations(tenant)


class _ClosableExporter(InMemoryTraceExporter):
    """An exporter that counts the closes it is handed."""

    def __init__(self) -> None:
        super().__init__()
        self.closed = 0

    def close(self) -> None:
        self.closed += 1


def test_closing_the_process_leaves_the_lent_exporter_open(tmp_path: Path) -> None:
    built = build_hub(tmp_path)
    exporter = _ClosableExporter()
    assert built.config is not None
    config = HubConfig(
        root=built.config.root, db_url=built.config.db_url, egress=EgressConfig(directory=tmp_path / "out")
    )
    opened = open_store_backed(
        connections_for_engine(built.engine),
        clock=FixedClock(built.clock.now()),
        config=config,
        platform_tracing=DisabledPlatformTracing(),
        environ={},
        actions=TEST_HUB_ACTIONS,
        trace_exporter=exporter,
        egress_boot=egress_boot(config.egress, EgressPathKey(b"k" * 32)),
    )
    process = opened.resolver
    assert process.get(TraceExportSweep | None) is not None
    writer = process.get(IEgressWriter)
    assert process.get(ConfiguredWriter).for_config(config.egress) is writer

    opened.close()

    assert exporter.closed == 0
