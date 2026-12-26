"""The hub process's composition root: it registers the hub graph, then opens the validated container over it.

The store-free graph declares each store-backed registration absent, and a graph without settings the settings ports.
Whether the trace and egress exports run is decided once, by the switches the root registers with, from the exporter
and the egress boot outcome it supplies. The process scope borrows every value it opens with; the :class:`HubProcess`
owns only the container, closing its tenant scopes and then the process scope."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import httpx2
from sqlalchemy import Engine

from winter_fleet.foundation.clock import ControlledClock, IClock
from winter_fleet.foundation.platform_tracing import wiring as platform_tracing_wiring
from winter_fleet.foundation.platform_tracing.handle import IPlatformTracing
from winter_fleet.foundation.registry.interface import Ref, port
from winter_fleet.foundation.registry.internal.recording import RecordingRegistry
from winter_fleet.foundation.registry.internal.translation import HUB_LIFETIMES, build_container
from winter_fleet.foundation.registry.scopes import OwnedChild, Resolver, ScopeValue, ScopeValues, supply
from winter_fleet.foundation.roles import collaborator
from winter_fleet.foundation.trace_export.exporter import ITraceExporter
from winter_fleet.foundation.trace_export.settings import TracingSettings
from winter_fleet.hub.api import wiring as api
from winter_fleet.hub.api.auth import TenantHostRegistries, TenantRunnerRegistries
from winter_fleet.hub.api.garden_formats import GardenFormats
from winter_fleet.hub.api.version_window import HubVersionWindow
from winter_fleet.hub.auth import wiring as auth
from winter_fleet.hub.auth.wiring import BorrowedOAuthClient
from winter_fleet.hub.config import HubConfig
from winter_fleet.hub.delivery import wiring as delivery
from winter_fleet.hub.delivery.action_registry import HubActions
from winter_fleet.hub.documents import wiring as documents
from winter_fleet.hub.domain.accountability import wiring as accountability_area
from winter_fleet.hub.domain.cadence import wiring as cadence_area
from winter_fleet.hub.domain.cadence.sweep import CadenceSweep, TenantCadence, TenantCadences
from winter_fleet.hub.domain.chunk import wiring as chunk_area
from winter_fleet.hub.domain.config import wiring as config_wiring
from winter_fleet.hub.domain.config_apply import wiring as config_apply
from winter_fleet.hub.domain.delivery import wiring as delivery_area
from winter_fleet.hub.domain.execution import wiring as execution
from winter_fleet.hub.domain.garden import wiring as garden_area
from winter_fleet.hub.domain.garden.findings import wiring as findings
from winter_fleet.hub.domain.graph import wiring as graph_area
from winter_fleet.hub.domain.kernel import wiring as kernel_area
from winter_fleet.hub.domain.observability import wiring as observability_area
from winter_fleet.hub.domain.observability.analytics.derivation import TenantEventDerivation, TenantEventDerivations
from winter_fleet.hub.domain.observability.egress.boot import EgressBoot
from winter_fleet.hub.domain.observability.forge_status import TenantAnnotation, TenantAnnotations
from winter_fleet.hub.domain.observability.tracing.repository import StepHydration, StepHydrations
from winter_fleet.hub.domain.operations import wiring as operations_area
from winter_fleet.hub.domain.projects import wiring as projects
from winter_fleet.hub.domain.runners import wiring as runners
from winter_fleet.hub.domain.runners.host import IReadHostRegistry
from winter_fleet.hub.domain.runners.registration import IReadRunnerRegistry
from winter_fleet.hub.domain.sweeps import wiring as sweeps
from winter_fleet.hub.domain.tenancy import wiring as tenancy
from winter_fleet.hub.domain.tenancy.teardown import ClosedTenantForgetting, TenantTeardownSweep
from winter_fleet.hub.domain.urgency import wiring as urgency_area
from winter_fleet.hub.domain.work_items import wiring as work_items_area
from winter_fleet.hub.domain.work_items.closure import CloseDrainSweep, CloseIntentDrainer, CloseIntentDrainers
from winter_fleet.hub.egress import wiring as egress
from winter_fleet.hub.events import wiring as events
from winter_fleet.hub.forge import wiring as forge
from winter_fleet.hub.graph_sync import GraphReconciliation, GraphReconciliations
from winter_fleet.hub.graph_sync import wiring as graph_sync_wiring
from winter_fleet.hub.graphs import PACKAGED as GRAPHS_PACKAGED
from winter_fleet.hub.graphs import PackagedGraphs
from winter_fleet.hub.live_config import wiring as live_config
from winter_fleet.hub.open_tenants import OpenTenants
from winter_fleet.hub.scopes import wiring as scopes
from winter_fleet.hub.scopes.environ import HubEnviron
from winter_fleet.hub.scopes.tenants import TenantContainers
from winter_fleet.hub.secrets import wiring as secrets
from winter_fleet.hub.settings import wiring as settings_wiring
from winter_fleet.hub.settings.graph import HubSettingsGraph
from winter_fleet.hub.store import wiring as store
from winter_fleet.hub.store.errors import HubStoreConnections
from winter_fleet.hub.store.internal.hub_event_log_store import HubEventLogStore
from winter_fleet.hub.store.internal.hub_scoped_reads import HubScopedReads
from winter_fleet.hub.system_artifacts import PACKAGED as SYSTEM_ARTIFACTS_PACKAGED
from winter_fleet.hub.system_artifacts import PackagedSystemArtifacts
from winter_fleet.hub.tenancy import StoreScope, TenantId, UnknownTenant
from winter_fleet.hub.work_sources import wiring as work_sources

if TYPE_CHECKING:
    from winter_fleet.cli.command_root import Area

#: The process scope's owner id.
HUB_OWNER = "hub"


@collaborator
@dataclass(frozen=True)
class HubProcess:
    """The hub's open process scope and the tenant scopes opened beneath it."""

    owner: OwnedChild
    tenants: TenantContainers

    @property
    def resolver(self) -> Resolver:
        """The process scope's guarded resolver."""
        return self.owner.resolver

    def close(self) -> None:
        """Close every tenant scope, then the process scope, attempting the second when the first fails."""
        try:
            self.tenants.close()
        finally:
            self.owner.close()


def register_hub(
    registry: RecordingRegistry,
    *,
    store_backed: bool,
    settings: bool = False,
    versions: bool = False,
    trace_export: bool = False,
    egress_export: bool = False,
    controlled_clock: bool = False,
) -> None:
    """Declare the hub graph: the scope inputs, the store adapters, the process lifecycle
    owners and the areas over them — or, store-free, each store-backed registration absent. ``settings``,
    ``versions``, ``trace_export`` and ``egress_export`` each make their keys present, else absent or ``None``;
    ``controlled_clock`` adds the clock controls on either graph."""
    scopes.register(registry)
    documents.register(registry)
    platform_tracing_wiring.register(registry)
    events.register(registry)
    settings_wiring.register_boot(registry)
    forge.register_process(registry)
    api.register_clock_controls(registry, controlled=controlled_clock)
    api.register_machine_credentials(registry)
    if store_backed:
        delivery.register(registry)
        scopes.register_tenants(registry)
        chunk_operations = store.register_chunk_operations(registry)
        hub_events = store.register_process(registry)
        invitations = store.register_tenant(registry)
        delivery.register_tenant(registry)
        delivery_area.register(registry, flows=chunk_operations.flows)
        close_drain = _register_chunk_operations(registry, chunk_operations)
        auth.register(registry, invitations=invitations)
        secrets.register(registry)
        findings.register(registry, store.register_findings(registry))
        kernel_area.register(registry, store.register_mark_icons(registry))
        graph_area.register(registry, store.register_graphs(registry))
        _register_urgency(registry)
        _register_garden(registry, formats=api.register(registry))
        cadence = _register_cadence(registry)
        _register_config(registry)
        _register_projects(registry)
        _register_fleet(registry, versions=versions)
        config_apply.register(registry)
        live_config.register(registry)
        forge.register_tenant(registry)
        work_sources.register(registry)
        store.register_narrowed_reads(registry)
        event_derivation, forge_status = _register_observability(registry, hub_events=hub_events)
        tenant_teardown = _register_tenancy(registry)
        trace_sweep, egress_sweep = _register_exports(registry, trace_export=trace_export, egress_export=egress_export)
        sweeps.register(
            registry,
            forge_status=forge_status,
            event_derivation=event_derivation,
            close_drain=close_drain,
            cadence=cadence,
            tenant_teardown=tenant_teardown,
            trace_export=trace_sweep,
            egress=egress_sweep,
        )
    else:
        store.register_process_absent(registry)
        delivery.register_absent(registry)
        scopes.register_tenants_absent(registry)
        store.register_tenant_absent(registry)
        delivery.register_tenant_absent(registry)
        delivery_area.register_absent(registry)
        store.register_chunk_operations_absent(registry)
        accountability_area.register_absent(registry)
        chunk_area.register_absent(registry)
        operations_area.register_absent(registry)
        work_items_area.register_absent(registry)
        auth.register_absent(registry)
        secrets.register_absent(registry)
        store.register_findings_absent(registry)
        findings.register_absent(registry)
        store.register_mark_icons_absent(registry)
        kernel_area.register_absent(registry)
        store.register_graphs_absent(registry)
        graph_area.register_absent(registry)
        store.register_urgency_absent(registry)
        urgency_area.register_absent(registry)
        store.register_garden_authoring_absent(registry)
        store.register_garden_materialization_absent(registry)
        store.register_garden_runs_absent(registry)
        garden_area.register_absent(registry)
        store.register_cadence_absent(registry)
        cadence_area.register_absent(registry)
        store.register_config_absent(registry)
        config_wiring.register_absent(registry)
        store.register_projects_absent(registry)
        projects.register_absent(registry)
        store.register_fleet_absent(registry)
        runners.register_absent(registry)
        execution.register_absent(registry)
        api.register_version_window_absent(registry)
        config_apply.register_absent(registry)
        live_config.register_absent(registry)
        forge.register_tenant_absent(registry)
        work_sources.register_absent(registry)
        store.register_narrowed_reads_absent(registry)
        store.register_observability_absent(registry)
        observability_area.register_absent(registry)
        store.register_exports_absent(registry)
        egress.register_absent(registry)
        observability_area.register_exports_absent(registry)
        api.register_absent(registry)
        store.register_tenancy_absent(registry)
        tenancy.register_absent(registry)
        graph_sync_wiring.register_absent(registry)
        sweeps.register_absent(registry)
    if store_backed and settings:
        settings_wiring.register(registry)
    else:
        settings_wiring.register_boot_source(registry)
        settings_wiring.register_absent(registry)


def _register_chunk_operations(registry: RecordingRegistry, refs: store.ChunkOperationsRefs) -> Ref[CloseDrainSweep]:
    """The accountability, chunk, chunk operations and work-items areas, over the tenant's act, per-concept chunk, flow
    and work-item stores, handing back the close drain's ``Ref``."""
    accountability_area.register(registry, acts=refs.acts)
    chunks = refs.chunks
    targets = chunk_area.ChunkStoreTargets(
        facts=chunks.facts,
        record=chunks.record,
        lifecycle=chunks.lifecycle,
        work_refs=chunks.work_refs,
        queue=chunks.queue,
        route=chunks.route,
        movement=chunks.movement,
        artifacts=chunks.artifacts,
        questions=chunks.questions,
        decisions=chunks.decisions,
        escalations=chunks.escalations,
        events=chunks.events,
        usage=chunks.usage,
        delivery=chunks.delivery,
        hub_exec=chunks.hub_exec,
        dependencies=chunks.dependencies,
        runner_requeues=chunks.runner_requeues,
    )
    chunk_area.register(registry, stores=targets, submissions=refs.flows, work_items=refs.work_items)
    operations_area.register(registry, withdrawals=refs.work_items)
    return work_items_area.register(registry, items=refs.work_items)


def _register_observability(
    registry: RecordingRegistry, *, hub_events: Ref[HubEventLogStore]
) -> observability_area.PassRefs:
    """The observability adapters, and the observability area's ports and services over them and the hub event log,
    handing back its passes' ``Ref``s."""
    refs = store.register_observability(registry)
    return observability_area.register(
        registry,
        segments=refs.segments,
        events=refs.events,
        event_queries=refs.event_queries,
        operational=refs.operational,
        env_timeline=refs.env_timeline,
        annotations=refs.annotations,
        hub_events=hub_events,
        invariants=refs.invariants,
    )


def _register_tenancy(registry: RecordingRegistry) -> Ref[TenantTeardownSweep]:
    """The tenancy adapters, the tenancy area's services over them, and the graph sync its tenant creation mints
    through, handing back the teardown sweep's ``Ref``."""
    refs = store.register_tenancy(registry)
    teardown = tenancy.register(registry, directory=refs.directory, teardowns=refs.teardowns, units=refs.units)
    graph_sync_wiring.register(registry)
    return teardown


def _register_exports(
    registry: RecordingRegistry, *, trace_export: bool, egress_export: bool
) -> observability_area.ExportSweepRefs:
    """The trace and egress stores and the egress adapters, and the observability area's exports over them — each
    export's sweep present only when its switch is set, and its ``Ref`` handed back, else ``None``."""
    refs = store.register_exports(registry)
    free_space = egress.register_probe(registry)
    writers: observability_area.EgressWriterRefs | None = None
    if egress_export:
        held = egress.register_writers(registry)
        writers = (held.configured, held.backfill)
    else:
        egress.register_writers_absent(registry)
    return observability_area.register_exports(
        registry,
        trace=refs.trace,
        egress=refs.egress,
        project_labels=refs.project_labels,
        free_space=free_space,
        trace_export=trace_export,
        egress_writers=writers,
    )


def _register_projects(registry: RecordingRegistry) -> None:
    """The project adapters, and the projects area's ports and services over them."""
    refs = store.register_projects(registry)
    projects.register(
        registry,
        projects=refs.projects,
        links=refs.links,
        positions=refs.positions,
        chunk_targets=refs.chunk_targets,
    )


def _register_fleet(registry: RecordingRegistry, *, versions: bool) -> None:
    """The fleet registry adapters, the runners area's ports and services over them, and the execution area's fleet
    services over the version window the root supplies — or none, its window absent."""
    refs = store.register_fleet(registry)
    runners.register(registry, runners=refs.runners, hosts=refs.hosts)
    if versions:
        execution.register(registry, versions=api.register_version_window(registry))
    else:
        api.register_version_window_absent(registry)
        execution.register(registry, versions=None)


def _register_garden(registry: RecordingRegistry, *, formats: Ref[GardenFormats]) -> None:
    """The garden authoring adapters, and the garden area's ports and services over them and the API edge's artifact
    formats."""
    refs = store.register_garden_authoring(registry)
    materialization = store.register_garden_materialization(registry)
    runs = store.register_garden_runs(registry)
    garden_area.register(
        registry,
        scopes=refs.scopes,
        routines=refs.routines,
        routine_scopes=refs.routine_scopes,
        run_contexts=refs.run_contexts,
        proposals=refs.proposals,
        closures=refs.closures,
        finding_sets=refs.finding_sets,
        deliveries=materialization.delivery,
        review_findings=materialization.review_findings,
        formats=formats,
        trends=runs.trends,
        sweeps=runs.sweeps,
        runs=runs.runs,
    )


def _register_cadence(registry: RecordingRegistry) -> Ref[CadenceSweep]:
    """The cadence adapters, and the cadence area's ports and services over them, handing back its sweep's ``Ref``."""
    refs = store.register_cadence(registry)
    return cadence_area.register(registry, cadences=refs.cadences, runs=refs.runs)


def _register_urgency(registry: RecordingRegistry) -> None:
    """The urgency adapters, and the urgency area's ports and services over them."""
    refs = store.register_urgency(registry)
    urgency_area.register(
        registry, urgencies=refs.urgencies, order=refs.order, settings=refs.settings, chunks=refs.chunks
    )


def _register_config(registry: RecordingRegistry) -> None:
    """The configured-record adapters, and the config area's ports over them."""
    refs = store.register_config(registry)
    config_wiring.register(
        registry,
        work_sources=refs.work_sources,
        repositories=refs.repositories,
        checks=refs.checks,
        forges=refs.forges,
        credentials=refs.credentials,
        secrets=refs.secrets,
        sealed=refs.secrets,
        secret_references=refs.secret_references,
        forge_references=refs.forge_references,
        credential_references=refs.credential_references,
        changes=refs.changes,
        apply_writer=refs.apply_writer,
        import_writer=refs.import_writer,
        revisions=refs.revisions,
    )


def process_values(
    *,
    clock: IClock,
    config: HubConfig,
    platform_tracing: IPlatformTracing,
    environ: Mapping[str, str],
    actions: HubActions,
    graphs: PackagedGraphs = GRAPHS_PACKAGED,
    system_artifacts: PackagedSystemArtifacts = SYSTEM_ARTIFACTS_PACKAGED,
) -> list[ScopeValue[Any]]:
    """The scope values every hub graph opens with; a controlled ``clock`` is also supplied as itself, for the graph
    its switch registers the clock controls in."""
    controlled = [supply(port(ControlledClock), clock)] if isinstance(clock, ControlledClock) else []
    return [
        *controlled,
        supply(port(IClock), clock),
        supply(port(HubConfig), config),
        supply(port(IPlatformTracing), platform_tracing),
        supply(port(HubEnviron), HubEnviron(environ)),
        supply(port(HubActions), actions),
        supply(port(PackagedGraphs), graphs),
        supply(port(PackagedSystemArtifacts), system_artifacts),
    ]


def store_backed_values(
    connections: HubStoreConnections,
    *,
    clock: IClock,
    config: HubConfig,
    platform_tracing: IPlatformTracing,
    environ: Mapping[str, str],
    actions: HubActions,
    settings: HubSettingsGraph | None = None,
    versions: HubVersionWindow | None = None,
    oauth_http_client: httpx2.Client | None = None,
    trace_exporter: ITraceExporter | None = None,
    tracing: TracingSettings | None = None,
    egress_boot: EgressBoot | None = None,
    graphs: PackagedGraphs = GRAPHS_PACKAGED,
    system_artifacts: PackagedSystemArtifacts = SYSTEM_ARTIFACTS_PACKAGED,
) -> ScopeValues:
    """The store-backed graph's scope values; ``settings`` is supplied only to a graph declaring the settings ports, and
    ``versions`` only to one declaring the version window. ``oauth_http_client`` is the OAuth client the caller lends,
    left ``None`` for the hub to open its own. ``trace_exporter`` is supplied only to a graph whose trace export runs;
    without ``tracing`` or ``egress_boot``, tracing is disabled and the fact export off."""
    values: list[ScopeValue[Any]] = [
        supply(port(HubStoreConnections), connections),
        supply(port(Engine), connections.engine),
        supply(port(BorrowedOAuthClient), BorrowedOAuthClient(oauth_http_client)),
        supply(port(TracingSettings), tracing if tracing is not None else TracingSettings("disabled")),
        supply(port(EgressBoot), egress_boot if egress_boot is not None else EgressBoot.off()),
        supply(port(StepHydrations), StepHydrations()),
        supply(port(GraphReconciliations), GraphReconciliations()),
        supply(port(ClosedTenantForgetting), ClosedTenantForgetting()),
        supply(port(CloseIntentDrainers), CloseIntentDrainers()),
        supply(port(TenantCadences), TenantCadences()),
        supply(port(TenantEventDerivations), TenantEventDerivations()),
        supply(port(TenantAnnotations), TenantAnnotations()),
        *process_values(
            clock=clock,
            config=config,
            platform_tracing=platform_tracing,
            environ=environ,
            actions=actions,
            graphs=graphs,
            system_artifacts=system_artifacts,
        ),
    ]
    if settings is not None:
        values.append(supply(port(HubSettingsGraph), settings))
    if versions is not None:
        values.append(supply(port(HubVersionWindow), versions))
    if trace_exporter is not None:
        values.append(supply(port(ITraceExporter), trace_exporter))
    return _scoped(values)


def build_store_backed(
    registry: RecordingRegistry,
    connections: HubStoreConnections,
    *,
    clock: IClock,
    config: HubConfig,
    platform_tracing: IPlatformTracing,
    environ: Mapping[str, str],
    actions: HubActions,
    settings: HubSettingsGraph | None = None,
    versions: HubVersionWindow | None = None,
    oauth_http_client: httpx2.Client | None = None,
    trace_exporter: ITraceExporter | None = None,
    tracing: TracingSettings | None = None,
    egress_boot: EgressBoot | None = None,
    graphs: PackagedGraphs = GRAPHS_PACKAGED,
    system_artifacts: PackagedSystemArtifacts = SYSTEM_ARTIFACTS_PACKAGED,
    areas: Iterable[Area] = (),
    values: Iterable[ScopeValue[Any]] = (),
) -> HubProcess:
    """Open the store-backed graph ``registry`` declares over the borrowed ``connections`` and process inputs. ``areas``
    join that one graph, borrowing ``values``."""
    for area in areas:
        area(registry)
    scoped = store_backed_values(
        connections,
        clock=clock,
        config=config,
        platform_tracing=platform_tracing,
        environ=environ,
        actions=actions,
        settings=settings,
        versions=versions,
        oauth_http_client=oauth_http_client,
        trace_exporter=trace_exporter,
        tracing=tracing,
        egress_boot=egress_boot,
        graphs=graphs,
        system_artifacts=system_artifacts,
    )
    supplied = _scoped([*scoped.items, *values])
    return store_backed_process(build_container(registry, HUB_LIFETIMES, owner=HUB_OWNER, values=supplied))


def store_backed_process(owner: OwnedChild) -> HubProcess:
    """The store-backed :class:`HubProcess` over its opened container, which is closed if the tenant reads fail. Its
    step hydration, graph reconciliation, close drain, cadence, event derivation and annotation accessors are bound
    over its tenant scopes, and its closed-tenant forgetting over them and the open tenants, before it is handed out."""
    resolver = owner.resolver
    try:
        reads = resolver.get(HubScopedReads)
        hydrations = resolver.get(StepHydrations)
        reconciliations = resolver.get(GraphReconciliations)
        drainers = resolver.get(CloseIntentDrainers)
        cadences = resolver.get(TenantCadences)
        derivations = resolver.get(TenantEventDerivations)
        annotations = resolver.get(TenantAnnotations)
        open_tenants = resolver.get(OpenTenants)
    except BaseException:
        owner.close()
        raise
    process = _process(owner, confirm_open=reads.tenants.confirm_open, open_tenants=reads.tenants.open_tenants)
    tenants = process.tenants
    resolver.get(TenantRunnerRegistries).bind(lambda tenant: tenants.resolve(StoreScope(tenant), IReadRunnerRegistry))
    resolver.get(TenantHostRegistries).bind(lambda tenant: tenants.resolve(StoreScope(tenant), IReadHostRegistry))
    hydrations.bind(lambda tenant: tenants.resolve(StoreScope(tenant), StepHydration))
    reconciliations.bind(lambda tenant: tenants.resolve(StoreScope(tenant), GraphReconciliation))
    drainers.bind(lambda tenant: tenants.resolve(StoreScope(tenant), CloseIntentDrainer))
    cadences.bind(lambda tenant: tenants.resolve(StoreScope(tenant), TenantCadence))
    derivations.bind(lambda tenant: tenants.resolve(StoreScope(tenant), TenantEventDerivation))
    annotations.bind(
        lambda tenant: tenants.resolve(StoreScope(tenant), TenantAnnotation), lambda: open_tenants.every().keys()
    )
    bind_closed_tenant_forgetting(process)
    return process


def bind_closed_tenant_forgetting(process: HubProcess) -> None:
    """Bind ``process``'s closed-tenant forgetting: a closed tenant's container scope goes first, whose finalizers close
    its configured clients and drop its broker; and the in-memory open set is read again last, so a request resolving
    the tenant meanwhile misses the scope cache and is refused by the store. Binding again replaces the binding."""
    tenants = process.tenants
    open_tenants = process.resolver.get(OpenTenants)

    def forget(tenant: TenantId) -> None:
        tenants.evict(tenant)
        open_tenants.refresh()

    process.resolver.get(ClosedTenantForgetting).bind(forget)


def build_store_free(
    registry: RecordingRegistry,
    *,
    clock: IClock,
    config: HubConfig,
    platform_tracing: IPlatformTracing,
    environ: Mapping[str, str],
    actions: HubActions,
    graphs: PackagedGraphs = GRAPHS_PACKAGED,
    system_artifacts: PackagedSystemArtifacts = SYSTEM_ARTIFACTS_PACKAGED,
) -> HubProcess:
    """Open the store-free graph ``registry`` declares; it holds no tenant, so every tenant open is refused."""
    values = process_values(
        clock=clock,
        config=config,
        platform_tracing=platform_tracing,
        environ=environ,
        actions=actions,
        graphs=graphs,
        system_artifacts=system_artifacts,
    )
    owner = build_container(registry, HUB_LIFETIMES, owner=HUB_OWNER, values=_scoped(values))
    process = _process(owner, confirm_open=_no_tenant, open_tenants=tuple)
    owner.resolver.get(TenantRunnerRegistries).bind(
        lambda tenant: process.tenants.resolve(StoreScope(tenant), IReadRunnerRegistry)
    )
    owner.resolver.get(TenantHostRegistries).bind(
        lambda tenant: process.tenants.resolve(StoreScope(tenant), IReadHostRegistry)
    )
    return process


def open_store_backed(
    connections: HubStoreConnections,
    *,
    clock: IClock,
    config: HubConfig,
    platform_tracing: IPlatformTracing,
    environ: Mapping[str, str],
    actions: HubActions,
    settings: HubSettingsGraph | None = None,
    versions: HubVersionWindow | None = None,
    oauth_http_client: httpx2.Client | None = None,
    trace_exporter: ITraceExporter | None = None,
    tracing: TracingSettings | None = None,
    egress_boot: EgressBoot | None = None,
    graphs: PackagedGraphs = GRAPHS_PACKAGED,
    system_artifacts: PackagedSystemArtifacts = SYSTEM_ARTIFACTS_PACKAGED,
    areas: Iterable[Area] = (),
    values: Iterable[ScopeValue[Any]] = (),
) -> HubProcess:
    """The hub's store-backed process, registered and opened; the settings ports are present only with ``settings``,
    and the version window only with ``versions``. The trace export runs only over a lent ``trace_exporter``, and the
    fact export only when ``egress_boot`` booted it on; a root that lends neither serves both off. ``areas`` and
    ``values`` join the one graph as :func:`build_store_backed` takes them."""
    return build_store_backed(
        registered(
            store_backed=True,
            settings=settings is not None,
            versions=versions is not None,
            trace_export=trace_exporter is not None,
            egress_export=egress_boot is not None and egress_boot.on(),
            controlled_clock=isinstance(clock, ControlledClock),
        ),
        connections,
        clock=clock,
        graphs=graphs,
        system_artifacts=system_artifacts,
        config=config,
        platform_tracing=platform_tracing,
        environ=environ,
        actions=actions,
        settings=settings,
        versions=versions,
        oauth_http_client=oauth_http_client,
        trace_exporter=trace_exporter,
        tracing=tracing,
        egress_boot=egress_boot,
        areas=areas,
        values=values,
    )


def open_store_free(
    *,
    clock: IClock,
    config: HubConfig,
    platform_tracing: IPlatformTracing,
    environ: Mapping[str, str],
    actions: HubActions,
    graphs: PackagedGraphs = GRAPHS_PACKAGED,
    system_artifacts: PackagedSystemArtifacts = SYSTEM_ARTIFACTS_PACKAGED,
) -> HubProcess:
    """The hub's store-free process, registered and opened."""
    return build_store_free(
        registered(store_backed=False, controlled_clock=isinstance(clock, ControlledClock)),
        clock=clock,
        config=config,
        platform_tracing=platform_tracing,
        environ=environ,
        actions=actions,
        graphs=graphs,
        system_artifacts=system_artifacts,
    )


def registered(
    *,
    store_backed: bool,
    settings: bool = False,
    versions: bool = False,
    trace_export: bool = False,
    egress_export: bool = False,
    controlled_clock: bool = False,
) -> RecordingRegistry:
    """A fresh registry holding the hub graph :func:`register_hub` declares."""
    registry = RecordingRegistry()
    register_hub(
        registry,
        store_backed=store_backed,
        settings=settings,
        versions=versions,
        trace_export=trace_export,
        egress_export=egress_export,
        controlled_clock=controlled_clock,
    )
    return registry


def _scoped(values: list[ScopeValue[Any]]) -> ScopeValues:
    return ScopeValues(tuple(values))


def _process(
    owner: OwnedChild, *, confirm_open: Callable[[TenantId], None], open_tenants: Callable[[], Iterable[TenantId]]
) -> HubProcess:
    return HubProcess(owner, TenantContainers(owner, confirm_open=confirm_open, open_tenants=open_tenants))


def _no_tenant(tenant: TenantId) -> None:
    raise UnknownTenant(tenant)
