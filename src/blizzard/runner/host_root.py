"""The host process scope and its runner children.

Infrastructure opens before the host's lifecycle holder is assembled over it; every host and runner service is
registered, and each runner child composes its roster entry as it opens."""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import tzinfo
from typing import Any, TypedDict, Unpack, cast

from blizzard.foundation.clock import IClock, IMonotonicClock, SystemClock, SystemMonotonicClock
from blizzard.foundation.flags import FlagRegistry, Flags
from blizzard.foundation.platform_tracing.handle import IPlatformTracing
from blizzard.foundation.registry.interface import Registry, port
from blizzard.foundation.registry.internal.recording import RecordingRegistry
from blizzard.foundation.registry.internal.translation import HOST_LIFETIMES, build_container
from blizzard.foundation.registry.scopes import OwnedChild, ScopeValue, ScopeValues, supply
from blizzard.foundation.roles import collaborator
from blizzard.foundation.trace_export.exporter import ITraceExporter
from blizzard.foundation.trace_export.settings import TracingSettings
from blizzard.runner import edge_wiring
from blizzard.runner import wiring as runner_wiring
from blizzard.runner.api.app_roles import (
    AppHubClient,
    BorrowedRunners,
    HostDeclaredSubscriptions,
    HostServedWorkspaces,
    HubProxyClient,
    HubRetryClock,
)
from blizzard.runner.api.wiring import HostRunnerRegistry
from blizzard.runner.auth import wiring as auth
from blizzard.runner.composition import (
    HostAttachments,
    HostProcess,
    RegistryOverrides,
    RunnerCompose,
    RunnerHarnessKey,
    ScopedRunnerChildren,
    build_host_of_one,
)
from blizzard.runner.config import RunnerConfig, SubscriptionDeclaration
from blizzard.runner.environments import wiring as environments
from blizzard.runner.environments.workspaces import HostWorkspaces
from blizzard.runner.events import wiring as events
from blizzard.runner.events.broker import EventBroker
from blizzard.runner.events.publisher import IRunnerEventPublisher
from blizzard.runner.harness import wiring as harness
from blizzard.runner.harness.binding_selection import BindingSelection
from blizzard.runner.harness.bundle import BundleSnapshot
from blizzard.runner.harness.harness_set import HarnessSets
from blizzard.runner.harness.registry import ICurrentHarnessRegistry, IHarnessKnownRegistry, IHarnessSelfTestRegistry
from blizzard.runner.host_config import BuiltRunner, HostConfig
from blizzard.runner.host_records import wiring as host_records
from blizzard.runner.hosting import wiring as hosting
from blizzard.runner.hosting.model import (
    RunnerProcess,
)
from blizzard.runner.hosting.ports import (
    IRunnerResume,
    IWiredRunner,
)
from blizzard.runner.hosting.reconcile import (
    HostRunnerRoster,
    HostRunnerSet,
    HostRunnerSets,
)
from blizzard.runner.hub import wiring as hub
from blizzard.runner.hub.flags import FlagsHolder
from blizzard.runner.hub.held_token import HubTokenHolder
from blizzard.runner.hub.host_options import HostHubOptions
from blizzard.runner.hub.host_registration import HostRegistration, HostRegistrationHolder
from blizzard.runner.hub.hub_version import HubVersionHolder
from blizzard.runner.hub.identity import RunnerIdentityHolder
from blizzard.runner.hub.identity_service import RetiredRunnerWatch
from blizzard.runner.hub.sealed_tokens import HubTokens
from blizzard.runner.leases import wiring as leases
from blizzard.runner.lifecycle import wiring as lifecycle
from blizzard.runner.lifecycle.registration import ISeedRunnerSettings
from blizzard.runner.listeners import Listeners
from blizzard.runner.loop import wiring as loop
from blizzard.runner.loop.host_tick import HostTickInForce
from blizzard.runner.operator import wiring as operator
from blizzard.runner.process import wiring as process
from blizzard.runner.process.child_env import ToolProfileHolder
from blizzard.runner.settings import wiring as settings
from blizzard.runner.settings_reader import RunnerSettingsReader
from blizzard.runner.status import wiring as status
from blizzard.runner.store.runner_bound import RunnerBoundConnections
from blizzard.runner.store.wiring import (
    HostStoreRefs,
    RunnerStoreRefs,
    register_handed_engine,
    register_host_settings_apply,
    register_host_stores,
    register_runner_admissions,
    register_runner_stores,
)
from blizzard.runner.store.wiring import (
    register_host_infrastructure as register_store_infrastructure,
)
from blizzard.runner.stores import HostStores, RunnerStores
from blizzard.runner.subscriptions import wiring as subscriptions
from blizzard.runner.throttle import wiring as throttle
from blizzard.runner.tracing import wiring as tracing
from blizzard.runner.tracing.host_options import HostTracingOptions, LentPlatformTracing, LentReceivedTelemetry
from blizzard.runner.tracing.received_export import IReceivedTelemetryExport
from blizzard.runner.tracing.receiving import TelemetryReceiver
from blizzard.runner.tracing.replay import LeaseTraceReplay
from blizzard.runner.tracing.runner_export import RunnerTraceOptions
from blizzard.runner.tracing.sweep import LeaseTraceSweep
from blizzard.runner.transcripts import wiring as transcripts
from blizzard.runner.transfer import wiring as transfer
from blizzard.runner.usage import wiring as usage
from blizzard.runner.usage.external_usage_sample import IAttemptLaneRoster
from blizzard.runner.usage.repository import IWriteExternalUsageAttemptRepository

#: The process scope's owner id.
HOST_OWNER = "host"


def register_host_store_graph(registry: Registry) -> HostStoreRefs:
    """Register host stores and their concept-owned ports over registered connections, clock and process probe."""
    stores = register_host_stores(registry)
    admissions = register_runner_admissions(registry)
    auth.register_host_store_ports(registry, stores.jti_cache)
    harness.register_host_store_ports(registry, stores.workspace_prompt)
    host_records.register_host_store_ports(registry, stores.workspaces, stores.subscriptions)
    hosting.register_host_store_ports(registry, stores.hosted_runners, stores.runner_audit, admissions)
    hub.register_host_store_ports(registry, stores.host_identity, stores.hub_tokens)
    lifecycle.register_host_store_ports(registry, stores.graph_artifacts, stores.daemon_liveness)
    settings.register_host_store_ports(registry, stores.settings, stores.pass_snapshot)
    throttle.register_host_store_ports(registry, stores.usage_limits)
    throttle.register(registry, stores.usage_limits)
    transfer.register_host_store_ports(registry, stores.host_ingests)
    usage.register_host_store_ports(registry, stores.external_usage, stores.host_lane)
    return stores


def register_runner_store_graph(registry: Registry) -> RunnerStoreRefs:
    """Register each runner child's bound stores and their concept-owned ports over registered engine, errors, clock
    and runner binding."""
    stores = register_runner_stores(registry)
    auth.register_runner_store_ports(registry, stores.tokens)
    environments.register_runner_store_ports(registry, stores.environments, stores.binding_recovery)
    harness.register_runner_store_ports(registry, stores.selftest_results)
    hub.register_runner_store_ports(registry, stores.identity, stores.outbound, stores.served_projects)
    leases.register_runner_store_ports(
        registry,
        stores.lease_record,
        stores.session,
        stores.liveness,
        stores.resume_intent,
        stores.lease_lock,
        stores.asks,
        stores.elicitations,
        stores.escalations,
        stores.execution_observations,
        stores.git_commit_declarations,
        stores.attachments,
        stores.requeue,
        stores.overload,
    )
    lifecycle.register_runner_store_ports(registry, stores.checks, stores.git_commit_declarations, stores.takeover)
    settings.register_runner_store_ports(registry, stores.settings)
    throttle.register_runner_store_ports(registry, stores.pause, stores.usage_limits)
    tracing.register_runner_store_ports(registry, stores.lease_traces)
    transcripts.register_runner_store_ports(registry, stores.invocation_boundaries, stores.transcript_ledger)
    usage.register_runner_store_ports(registry, stores.usage, stores.external_usage)
    return stores


def register_runner_child_graph(registry: Registry) -> None:
    """Register each runner child's hub-area holders, retirement watch, lease tracing, environment release, and lease
    and pause services over its registered stores and the collaborators its edge registers."""
    retirement = hosting.register_runner_infrastructure(registry)
    hub.register_runner_infrastructure(registry, retirement)
    tracing.register_runner_tracing(registry)
    lifecycle.register_runner_release(registry)
    leases.register_runner_services(registry)
    throttle.register_runner_services(registry)
    harness.register_runner_services(registry)


def register_served_areas(registry: Registry) -> None:
    """Register each area's keys the served app reads over the host's."""
    hub.register_served(registry)
    status.register_served(registry)
    register_store_served_areas(registry)


def register_store_served_areas(registry: Registry) -> None:
    """Register the keys the served app reads over each store-backed area's stores, on any graph holding them."""
    usage.register_served(registry)
    host_records.register_served(registry)
    hosting.register_served(registry)
    lifecycle.register_served(registry)
    environments.register_served(registry)
    leases.register_served(registry)


def register_host_infrastructure(
    registry: Registry,
    *,
    registered: bool = False,
    settings_in_force: bool = False,
    store_hosts: bool = False,
    records_reconcile: bool = False,
) -> HostStoreRefs:
    """Register infrastructure over borrowed config, clocks and platform tracing; ``store_hosts`` registers the
    reconcile starting each runner the store comes to host, else absent. Settings in force always bring the reconcile
    of the host's records; without them, only ``records_reconcile`` registers it."""
    register_store_infrastructure(registry)
    process.register_host_infrastructure(registry)
    subscriptions.register_host_infrastructure(registry)
    tracing.register_host_infrastructure(registry)
    hosting.register_host_infrastructure(registry, store_hosts=store_hosts)
    hub_client = hub.register_host_infrastructure(registry, registered=registered)
    if hub_client is not None:
        hosting.register_host_hub_port(registry, hub_client)
    lifecycle.register_host_infrastructure(registry, registered=registered)
    runner_wiring.register_host_infrastructure(registry)
    edge_wiring.register_runner_children(registry)
    register_runner_store_graph(registry)
    register_runner_child_graph(registry)
    stores = register_host_store_graph(registry)
    runner_wiring.register_host_settings(registry)
    if settings_in_force:
        runner_wiring.register_settings_in_force(registry)
        settings.register_authoring(registry)
        settings.register_apply_unit(registry, register_host_settings_apply(registry))
    else:
        runner_wiring.register_settings_in_force_absent(registry, records_reconcile=records_reconcile)
        settings.register_authoring_absent(registry)
    status.register_host_infrastructure(registry, stores.invariants)
    runner_wiring.register_hosted_runners(registry)
    edge_wiring.register_hosted_runners(registry, store_hosts=store_hosts, registered=registered)
    edge_wiring.register_host_app(registry)
    register_served_areas(registry)
    edge_wiring.register_host_settings_application(registry, settings_in_force=settings_in_force)
    return stores


#: The host-lifetime services the host root builds when it opens, before it serves.
HOST_EAGER: tuple[Any, ...] = (
    HostStores,
    HubTokens,
    EventBroker | None,
    tzinfo,
    Listeners,
    ToolProfileHolder,
    FlagRegistry,
    Flags,
    HostRegistrationHolder,
    hub.HostHubTransport | None,
    hub.IHostHubClient | None,
    HostRegistration | None,
    lifecycle.HostLaneDrain | None,
    TelemetryReceiver,
    subscriptions.LazyUsageHttpClient,
    status.HostInvariantCheck,
    hosting.RetirementNotices,
    process.IProcessProbe,
    process.IChildProcesses,
    HostWorkspaces,
)


def open_host_infrastructure(
    config: RunnerConfig,
    clock: IClock,
    monotonic_clock: IMonotonicClock,
    runtime: runner_wiring.HostRuntimeOptions,
    hub_options: HostHubOptions,
    tracing_options: HostTracingOptions,
    *,
    lent_tracing: LentPlatformTracing | None = None,
    lent_telemetry: LentReceivedTelemetry | None = None,
    tick_in_force: HostTickInForce[SubscriptionDeclaration],
    roster: HostRunnerRoster,
    host_config: HostConfig,
    settings_in_force: bool,
    store_hosts: bool,
    records_reconcile: bool = False,
    extend: Callable[[RecordingRegistry], None] | None = None,
    extra_values: ScopeValues | None = None,
    overrides: RegistryOverrides | None = None,
) -> OwnedChild:
    """Open and eagerly acquire the host scope before the host process is built over it. The caller transfers this
    owner to the host and closes it after all runner scopes. ``settings_in_force`` and ``records_reconcile`` are
    :func:`register_host_infrastructure`'s; ``overrides`` replaces the recorded graph's registrations."""
    registry = RecordingRegistry()
    runner_wiring.register_infrastructure_contexts(registry)
    register_host_infrastructure(
        registry,
        registered=bool(hub_options.token),
        settings_in_force=settings_in_force,
        store_hosts=store_hosts,
        records_reconcile=records_reconcile,
    )
    if extend is not None:
        extend(registry)
    values = ScopeValues(
        (
            supply(port(RunnerConfig), config),
            supply(port(HostConfig), host_config),
            supply(port(IClock), clock),
            supply(port(IMonotonicClock), monotonic_clock),
            supply(port(runner_wiring.HostRuntimeOptions), runtime),
            supply(port(HostHubOptions), hub_options),
            supply(port(HostTracingOptions), tracing_options),
            supply(port(LentPlatformTracing), lent_tracing or LentPlatformTracing()),
            supply(port(LentReceivedTelemetry), lent_telemetry or LentReceivedTelemetry()),
            supply(port(HostTickInForce[SubscriptionDeclaration]), tick_in_force),
            supply(port(IAttemptLaneRoster), roster),
            supply(port(HostRunnerRoster), roster),
            *(extra_values.items if extra_values is not None else ()),
        )
    )
    owner = build_container(
        registry,
        HOST_LIFETIMES,
        owner=HOST_OWNER,
        values=values,
        overrides=overrides(registry) if overrides is not None else None,
    )
    try:
        for key in HOST_EAGER:
            owner.resolver.get(key)
    except BaseException as failure:
        try:
            owner.close()
        except BaseException as cleanup:
            failure.add_note(f"closing host infrastructure after opening also failed: {cleanup!r}")
        raise
    return owner


class _AttachedRoots:
    """Serialize attachment and teardown of independent sets sharing a process scope."""

    def __init__(self, owner: OwnedChild, attachments: HostAttachments) -> None:
        self.owner = owner
        self.attachments = attachments
        self.sets: list[HostRunnerSet[Any, Any, Any]] = []
        self.closed = False
        self.owner_claimed = False
        self.condition = threading.Condition(attachments.roots_lock)
        self.closing: dict[int, int] = {}
        self.closing_sets: dict[int, HostRunnerSet[Any, Any, Any]] = {}
        self.owner_closing: int | None = None
        self.deferred_owner: int | None = None

    def close(self, only: HostRunnerSet[Any, Any, Any] | None = None) -> None:
        thread = threading.get_ident()
        with self.condition:
            if only is None:
                if self.closed:
                    if thread in self.closing.values():
                        return
                    if any(runners.active_on_this_thread() for runners in (*self.sets, *self.closing_sets.values())):
                        raise RuntimeError("cannot close the host scope from an active runner operation")
                    while self.owner_closing is not None and self.owner_closing != thread:
                        self.condition.wait()
                    return
                if thread in self.closing.values():
                    self.deferred_owner = thread
                    return
                if any(runners.active_on_this_thread() for runners in self.sets):
                    raise RuntimeError("cannot close the host scope from an active runner operation")
                self.closed = True
                self.owner_closing = thread
                while any(owner != thread for owner in self.closing.values()):
                    self.condition.wait()
                sets = tuple(reversed(self.sets))
                self.sets.clear()
                for runners in sets:
                    self.closing[id(runners)] = thread
                    self.closing_sets[id(runners)] = runners
            else:
                if only not in self.sets:
                    # A finalizer already closing one set must not join another set whose finalizer could join it.
                    # The owning close still joins both sets; callers outside a set teardown join this set here.
                    if thread in self.closing.values():
                        return
                    while id(only) in self.closing and self.closing[id(only)] != thread:
                        self.condition.wait()
                    return
                if only.active_on_this_thread():
                    raise RuntimeError("cannot close a runner set from its active operation")
                self.sets.remove(only)
                sets = (only,)
                self.closing[id(only)] = thread
                self.closing_sets[id(only)] = only
        failure: BaseException | None = None
        try:
            for runners in sets:
                try:
                    runners.close_all()
                except BaseException as cleanup:
                    if failure is None:
                        failure = cleanup
                    else:
                        failure.add_note(f"closing another runner set also failed: {cleanup!r}")
                finally:
                    if only is None:
                        with self.condition:
                            del self.closing[id(runners)]
                            del self.closing_sets[id(runners)]
                            self.condition.notify_all()
            if only is None:
                try:
                    self.owner.close()
                except BaseException as cleanup:
                    if failure is None:
                        failure = cleanup
                    else:
                        failure.add_note(f"closing the process scope after it also failed: {cleanup!r}")
        finally:
            deferred = False
            with self.condition:
                if only is None:
                    for runners in sets:
                        self.closing.pop(id(runners), None)
                        self.closing_sets.pop(id(runners), None)
                    self.owner_closing = None
                else:
                    del self.closing[id(only)]
                    del self.closing_sets[id(only)]
                    if self.deferred_owner == thread and thread not in self.closing.values():
                        self.deferred_owner = None
                        deferred = True
                self.condition.notify_all()
        if deferred:
            try:
                self.close()
            except BaseException as cleanup:
                if failure is None:
                    failure = cleanup
                else:
                    failure.add_note(f"closing the process scope after it also failed: {cleanup!r}")
        if failure is not None:
            raise failure


#: Built as a runner child opens, so a bad roster entry fails the opening.
RUNNER_EAGER: tuple[Any, ...] = (
    RunnerIdentityHolder,
    RunnerStores,
    RunnerBoundConnections,
    HubTokenHolder,
    HubVersionHolder,
    FlagsHolder,
    HarnessSets,
    RunnerHarnessKey,
    IHarnessKnownRegistry,
    ICurrentHarnessRegistry,
    IHarnessSelfTestRegistry,
    TracingSettings,
    LeaseTraceSweep | None,
    LeaseTraceReplay,
    RunnerSettingsReader | None,
    ISeedRunnerSettings | None,
    RetiredRunnerWatch,
    IWriteExternalUsageAttemptRepository,
    IRunnerEventPublisher | None,
    RunnerProcess,
)


def _child_values(compose: RunnerCompose | None) -> ScopeValues:
    """What each runner child is opened with beyond its :class:`BuiltRunner`: its compose options and its trace
    export's options."""
    runner_compose = compose if compose is not None else RunnerCompose()
    options = RunnerTraceOptions(runner_compose.environment(), runner_compose.trace_exporter)
    return ScopeValues((supply(port(RunnerCompose), runner_compose), supply(port(RunnerTraceOptions), options)))


@collaborator
@dataclass(frozen=True)
class HostRoot[W: IWiredRunner, R: IRunnerResume]:
    """The host's open process scope and the runner set that owns the runner scopes beneath it."""

    owner: OwnedChild
    runners: HostRunnerSet[BuiltRunner, W, R]
    owns_owner: bool
    _attached: _AttachedRoots = field(repr=False, compare=False)

    @classmethod
    def attach(
        cls,
        owner: OwnedChild,
        host: HostProcess,
        host_config: HostConfig,
        *,
        compose: RunnerCompose | None = None,
        eager: Sequence[Any] = RUNNER_EAGER,
        owns_owner: bool = False,
    ) -> HostRoot[W, R]:
        """Attach the assembled host to the already-open process scope and bind its runner children. ``host_config``
        is the one the scope was opened with; any other is refused."""
        attachments = owner.resolver.get(HostAttachments)
        with attachments.roots_lock:
            attached = cast("_AttachedRoots | None", attachments.roots)
            if attached is not None and attached.closed:
                raise RuntimeError("the host roots are closed")
            if attached is not None and owns_owner and attached.owner_claimed:
                raise RuntimeError("the host scope already has an owning root")
            if attached is None:
                attached = _AttachedRoots(owner, attachments)
                attachments.roots = attached
            try:
                return cls._attach_locked(
                    owner, host, host_config, attachments, attached, compose=compose, eager=eager, owns_owner=owns_owner
                )
            except BaseException as failure:
                if owns_owner and not attached.sets:
                    attached.closed = True
                    try:
                        owner.close()
                    except BaseException as cleanup:
                        failure.add_note(f"closing the process scope after it also failed: {cleanup!r}")
                raise

    @classmethod
    def _attach_locked(
        cls,
        owner: OwnedChild,
        host: HostProcess,
        host_config: HostConfig,
        attachments: HostAttachments,
        attached: _AttachedRoots,
        *,
        compose: RunnerCompose | None,
        eager: Sequence[Any],
        owns_owner: bool,
    ) -> HostRoot[W, R]:
        if owner.resolver.get(HostConfig) is not host_config:
            raise ValueError("the root's host config is not the one its host was built from")
        # The attachments' lock covers both registration and shutdown.
        already_attached = attachments.host is not None
        attachments.attach(host)
        runners = cast(
            "HostRunnerSet[BuiltRunner, W, R]",
            owner.resolver.get(HostRunnerSets).open()
            if already_attached
            else owner.resolver.get(HostRunnerSet[Any, Any, Any]),
        )
        runners.bind(ScopedRunnerChildren(owner, tuple(eager), _child_values(compose)))
        if owns_owner:
            attached.owner_claimed = True
            host.infrastructure_transferred = True
        attached.sets.append(runners)
        host.root_close = attached.close
        return cls(owner, runners, owns_owner, attached)

    @classmethod
    def serving(
        cls,
        host: HostProcess,
        host_config: HostConfig,
        *,
        compose: RunnerCompose | None = None,
        owns_infrastructure: bool = False,
    ) -> HostRoot[W, R]:
        """The serving root over ``host``, each runner child composing its runner as it opens, so a bad entry fails
        the child's opening."""
        return cls.attach(host.infrastructure, host, host_config, compose=compose, owns_owner=owns_infrastructure)

    def close(self) -> None:
        """Close every runner the set holds, then — when this root owns it — the process scope, attempting the second
        when the first fails."""
        self._attached.close(None if self.owns_owner else self.runners)


@dataclass(frozen=True)
class OpenedHost:
    """A host, its owning root and runner children opened beneath it but not yet served."""

    host: HostProcess
    root: HostRoot[Any, Any]
    children: tuple[OwnedChild, ...]
    #: Each child's runner, composed as its child opened, in the children's order.
    runners: tuple[RunnerProcess, ...]
    _closing: contextlib.ExitStack = field(repr=False, compare=False)

    def close(self) -> None:
        self._closing.close()


def open_host(
    host: HostProcess,
    host_config: HostConfig,
    runners: Sequence[BuiltRunner] = (),
    *,
    compose: RunnerCompose | None = None,
) -> OpenedHost:
    """:meth:`HostRoot.serving` over ``host`` and a child beneath it for each of ``runners``, composed under
    ``compose`` and held among the host's runners. The opened host owns ``host``: a failure closes what opened, then
    ``host``."""
    closing = contextlib.ExitStack()
    try:
        closing.callback(host.close)
        roster = host.infrastructure.resolver.get(HostRunnerRoster)
        ids = {runner.runner_id for runner in roster.current()}
        for built in runners:
            if built.id in ids:
                raise RuntimeError(f"runner {built.id}: already held by the host")
            ids.add(built.id)
        root = HostRoot[Any, Any].serving(host, host_config, compose=compose, owns_infrastructure=True)
        closing.callback(root.close)
        children: list[OwnedChild] = []
        composed: list[RunnerProcess] = []
        with root.runners.reserve_batch([built.id for built in runners]) as claims:
            for built in runners:
                runner, child = root.runners.open_composed(built, reservation=claims[built.id])
                closing.callback(root.runners.close_graph, runner, child)
                children.append(child)
                composed.append(runner)
        roster.hold((*roster.current(), *composed))
        return OpenedHost(host, root, tuple(children), tuple(composed), closing.pop_all())
    except BaseException as failure:
        try:
            closing.close()
        except BaseException as cleanup:
            failure.add_note(f"closing the host after opening also failed: {cleanup!r}")
        raise


class StandaloneOptions(TypedDict, total=False):
    """What a standalone opening builds its host of one and composes its runner with, beyond the runner itself."""

    events: EventBroker | None
    bundle: BundleSnapshot | None
    selection: BindingSelection | None
    publish_bundle: bool
    environ: Mapping[str, str] | None
    trace_exporter: ITraceExporter | None
    platform_tracing: IPlatformTracing | None
    received_telemetry: IReceivedTelemetryExport | None
    #: The host's own credential, so a runner of a registered host leaves its roster to the host.
    host_token: str
    monotonic_clock: IMonotonicClock | None
    #: Whether the runner gets its settings reader and seed — only the verb that reads its settings.
    settings: bool
    #: Whether the host's token keys resolve at their first use, for a verb refusing other faults ahead of a key's.
    defer_token_keys: bool


def open_standalone(host_config: HostConfig, built: BuiltRunner, **options: Unpack[StandaloneOptions]) -> OpenedHost:
    """A host of one for ``built``, from its config, and the host root opened over it with ``built``'s child beneath
    it, for the standalone commands that drive one runner: :func:`open_host_of_one`, then
    :func:`open_standalone_runner`."""
    host = open_host_of_one(built.config, host_config, clock=SystemClock(), **options)
    return open_standalone_runner(host, host_config, built, **options)


def open_host_of_one(
    config: RunnerConfig, host_config: HostConfig, *, clock: IClock, **options: Unpack[StandaloneOptions]
) -> HostProcess:
    """The host of one a standalone command opens over ``config``, its wall clock ``clock``, with no runner on it
    yet; its settings reader reads over ``host_config``. The caller owns it until :func:`open_standalone_runner`
    takes it."""
    return build_host_of_one(
        config,
        host_config,
        clock=clock,
        events=options.get("events"),
        environ=options.get("environ"),
        platform_tracing=options.get("platform_tracing"),
        received_telemetry=options.get("received_telemetry"),
        host_token=options.get("host_token", ""),
        monotonic_clock=options.get("monotonic_clock"),
        defer_token_keys=options.get("defer_token_keys", False),
    )


def open_standalone_runner(
    host: HostProcess, host_config: HostConfig, built: BuiltRunner, **options: Unpack[StandaloneOptions]
) -> OpenedHost:
    """The host root opened over the host of one ``host`` with ``built``'s child beneath it, through its runner set.
    The runner is composed with no settings reader unless ``settings`` asks for one, over the host's reader. The
    opened host owns ``host``: a failure closes it."""
    selection = options.get("selection")
    compose = RunnerCompose(
        publish=frozenset({built.id}) if options.get("publish_bundle", False) else frozenset(),
        bundles={built.id: options.get("bundle")},
        selections={built.id: selection} if selection is not None else {},
        environ=options.get("environ"),
        trace_exporter=options.get("trace_exporter"),
        settings=options.get("settings", False),
    )
    return open_host(host, host_config, (built,), compose=compose)


def host_free_registered(*, stored: bool) -> RecordingRegistry:
    """What the graph an app built without a host root declares, recorded and not yet built: over the engine its
    opener hands it when ``stored``, each store-backed area's ports and services over its stores, else each declared
    absent or ``None``."""
    registry = RecordingRegistry()
    edge_wiring.register_host_free_app(registry)
    process.register_host_infrastructure(registry)
    hub.register_host_free(registry)
    status.register_host_free(registry)
    tracing.register_host_free(registry)
    loop.register_host_free(registry)
    events.register_host_free(registry)
    leases.register_host_free(registry)
    lifecycle.register_host_free(registry)
    operator.register_host_free(registry)
    transcripts.register_host_free(registry)
    settings.register_authoring_none(registry)
    runner_wiring.register_host_settings_absent(registry)
    if stored:
        register_handed_engine(registry)
        edge_wiring.register_host_free_stores(registry)
        register_host_store_graph(registry)
        stores = register_runner_store_graph(registry)
        leases.register_runner_services(registry)
        throttle.register_runner_services(registry)
        register_store_served_areas(registry)
        harness.register_host_free(registry, stores.selftest_results)
    else:
        edge_wiring.register_host_free_unbound(registry)
        auth.register_store_free(registry)
        environments.register_store_free(registry)
        host_records.register_store_free(registry)
        hosting.register_store_free(registry)
        hub.register_store_free(registry)
        leases.register_store_free(registry)
        lifecycle.register_store_free(registry)
        throttle.register_absent(registry)
        throttle.register_store_free(registry)
        usage.register_store_free(registry)
        harness.register_host_free(registry, None)
    return registry


def open_host_free(
    config: RunnerConfig,
    runners: HostRunnerRegistry,
    *,
    clock: IClock,
    hub_client: AppHubClient,
    hub_proxy_client: HubProxyClient,
    retry_clock: IMonotonicClock,
    served_workspaces: HostServedWorkspaces,
    declared_subscriptions: HostDeclaredSubscriptions,
    flags: Flags,
    tracing: TracingSettings,
    engine: ScopeValue[Any] | None = None,
    overrides: RegistryOverrides | None = None,
) -> OwnedChild:
    """The graph an app built without a host root serves from: its app services over the values it is handed — its
    stores over the engine ``engine`` supplies, absent without one — and each service only a host builds declared
    ``None`` or absent; ``overrides`` replaces its registrations before it is validated."""
    registry = host_free_registered(stored=engine is not None)
    values = ScopeValues(
        (
            supply(port(RunnerConfig), config),
            supply(port(IClock), clock),
            # Real OS processes are waited on over it, so real time — never the retry clock, which tests control.
            supply(port(IMonotonicClock), SystemMonotonicClock()),
            supply(port(BorrowedRunners), BorrowedRunners(runners)),
            supply(port(AppHubClient), hub_client),
            supply(port(HubProxyClient), hub_proxy_client),
            supply(port(HubRetryClock), HubRetryClock(retry_clock)),
            supply(port(HostServedWorkspaces), served_workspaces),
            supply(port(HostDeclaredSubscriptions), declared_subscriptions),
            supply(port(Flags), flags),
            supply(port(TracingSettings), tracing),
            *((engine,) if engine is not None else ()),
        )
    )
    return build_container(
        registry,
        HOST_LIFETIMES,
        owner=HOST_OWNER,
        values=values,
        overrides=overrides(registry) if overrides is not None else None,
    )
