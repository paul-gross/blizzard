"""The host process scope and its runner children.

Infrastructure opens before the legacy host assembler. Named legacy leaves bridge the remaining runner composition;
adopted host services depend on registered infrastructure rather than the assembled host."""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import tzinfo
from typing import Any, TypedDict, Unpack, cast

from blizzard.foundation.clock import IClock, IMonotonicClock, SystemClock
from blizzard.foundation.flags import FlagRegistry, Flags
from blizzard.foundation.platform_tracing.handle import IPlatformTracing
from blizzard.foundation.registry.interface import port
from blizzard.foundation.registry.internal.recording import RecordingRegistry
from blizzard.foundation.registry.internal.translation import HOST_LIFETIMES, build_container
from blizzard.foundation.registry.legacy import LegacyRegistry
from blizzard.foundation.registry.scopes import OwnedChild, ScopeValues, supply
from blizzard.foundation.roles import collaborator
from blizzard.foundation.store.readiness import ReadinessService
from blizzard.foundation.trace_export.exporter import ITraceExporter
from blizzard.runner import host_legacy
from blizzard.runner import wiring as runner_wiring
from blizzard.runner.api.app_roles import (
    AppHubClient,
    BorrowedRunners,
    HostDeclaredSubscriptions,
    HostServedWorkspaces,
    HubRetryClock,
)
from blizzard.runner.api.wiring import HostRunnerRegistry
from blizzard.runner.auth import wiring as auth
from blizzard.runner.auth.jti_cache import IJtiCache
from blizzard.runner.composition import (
    HostProcess,
    HostRunnerSet,
    IRunnerResume,
    IWiredRunner,
    RunnerCompose,
    RunnerProcess,
    build_host_of_one,
)
from blizzard.runner.config import RunnerConfig, SubscriptionDeclaration
from blizzard.runner.environments import wiring as environments
from blizzard.runner.environments.workspaces import HostWorkspaces
from blizzard.runner.events.broker import EventBroker
from blizzard.runner.harness import wiring as harness
from blizzard.runner.harness.binding_selection import BindingSelection
from blizzard.runner.harness.bundle import BundleSnapshot
from blizzard.runner.harness.harness_set import HarnessSets
from blizzard.runner.harness.registry import IHarnessKnownRegistry, IHarnessSelfTestRegistry
from blizzard.runner.host_config import BuiltRunner, HostConfig
from blizzard.runner.host_records import wiring as host_records
from blizzard.runner.host_settings_reader import HostSettingsInForce, HostSettingsReader
from blizzard.runner.hosting import wiring as hosting
from blizzard.runner.hosting.ports import IWriteHostedRunnerRepository
from blizzard.runner.hub import wiring as hub
from blizzard.runner.hub.flags import FlagsHolder
from blizzard.runner.hub.host_identity import ICurrentHostIdentity
from blizzard.runner.hub.host_options import HostHubOptions
from blizzard.runner.hub.host_registration import HostRegistration, HostRegistrationHolder, ICurrentHostRegistration
from blizzard.runner.hub.identity import ICurrentRunnerIdentity, RunnerIdentityHolder
from blizzard.runner.hub.sealed_tokens import HubTokens
from blizzard.runner.leases import wiring as leases
from blizzard.runner.lifecycle import wiring as lifecycle
from blizzard.runner.listeners import Listeners
from blizzard.runner.loop.host_tick import HostTickInForce
from blizzard.runner.loop.step_passes import HostPassStepper
from blizzard.runner.process import wiring as process
from blizzard.runner.process.child_env import ToolProfileHolder
from blizzard.runner.process.internal.linux_process_probe import LinuxProcessProbe
from blizzard.runner.settings import wiring as settings
from blizzard.runner.status import wiring as status
from blizzard.runner.store import host_resources
from blizzard.runner.store.wiring import HostStoreRefs, RunnerStoreRefs, register_host_stores, register_runner_stores
from blizzard.runner.stores import HostReadStores, HostStores
from blizzard.runner.subscriptions import wiring as subscriptions
from blizzard.runner.throttle import wiring as throttle
from blizzard.runner.throttle.usage_limits import IWriteSubscriptionUsageLimitRepository
from blizzard.runner.tracing import wiring as tracing
from blizzard.runner.tracing.host_options import HostTracingOptions
from blizzard.runner.tracing.internal.runner_export import RunnerTraceExportFactory
from blizzard.runner.tracing.received_export import IReceivedTelemetryExport
from blizzard.runner.tracing.receiving import TelemetryReceiver
from blizzard.runner.tracing.runner_export import RunnerTraceOptions
from blizzard.runner.transcripts import wiring as transcripts
from blizzard.runner.transfer import wiring as transfer
from blizzard.runner.usage import wiring as usage
from blizzard.runner.usage.external_usage_sample import IAttemptLaneRoster

#: The process scope's owner id.
HOST_OWNER = "host"


def register_host_store_graph(registry: LegacyRegistry) -> HostStoreRefs:
    """Register host stores and their concept-owned ports over registered connections, clock and process probe."""
    stores = register_host_stores(registry)
    auth.register_host_store_ports(registry, stores.jti_cache)
    harness.register_host_store_ports(registry, stores.workspace_prompt)
    host_records.register_host_store_ports(registry, stores.workspaces, stores.subscriptions)
    hosting.register_host_store_ports(registry, stores.hosted_runners)
    hub.register_host_store_ports(registry, stores.host_identity, stores.hub_tokens)
    lifecycle.register_host_store_ports(registry, stores.graph_artifacts, stores.daemon_liveness)
    settings.register_host_store_ports(registry, stores.settings, stores.pass_snapshot)
    throttle.register_host_store_ports(registry, stores.usage_limits)
    throttle.register(registry, stores.usage_limits)
    transfer.register_host_store_ports(registry, stores.host_ingests)
    usage.register_host_store_ports(registry, stores.external_usage, stores.host_lane)
    return stores


def register_runner_store_graph(registry: LegacyRegistry) -> RunnerStoreRefs:
    """Register each runner child's bound stores and their concept-owned ports over registered engine, errors, clock
    and runner binding."""
    stores = register_runner_stores(registry)
    auth.register_runner_store_ports(registry, stores.tokens)
    environments.register_runner_store_ports(registry, stores.environments)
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


def register_runner_child_graph(registry: LegacyRegistry) -> None:
    """Register each runner child's hub-area holders, retirement watch, lease tracing, environment release, and lease
    and pause services over its registered stores and the collaborators its edge registers."""
    retirement = hosting.register_runner_infrastructure(registry)
    hub.register_runner_infrastructure(registry, retirement)
    tracing.register_runner_tracing(registry)
    lifecycle.register_runner_release(registry)
    leases.register_runner_services(registry)
    throttle.register_runner_services(registry)
    harness.register_runner_services(registry)


def register_host_infrastructure(
    registry: LegacyRegistry, *, registered: bool = False, settings_in_force: bool = False, store_hosts: bool = False
) -> HostStoreRefs:
    """Register infrastructure over borrowed config, clocks and platform tracing; ``store_hosts`` registers the
    reconcile starting each runner the store comes to host, else absent."""
    host_resources.register(registry)
    process.register_host_infrastructure(registry)
    subscriptions.register_host_infrastructure(registry)
    tracing.register_host_infrastructure(registry)
    hosting.register_host_infrastructure(registry)
    hub_client = hub.register_host_infrastructure(registry, registered=registered)
    if hub_client is not None:
        hosting.register_host_hub_port(registry, hub_client)
    lifecycle.register_host_infrastructure(registry, registered=registered)
    runner_wiring.register_host_infrastructure(registry)
    host_legacy.register_runner_children(registry)
    register_runner_store_graph(registry)
    register_runner_child_graph(registry)
    stores = register_host_store_graph(registry)
    runner_wiring.register_host_settings(registry)
    if settings_in_force:
        runner_wiring.register_settings_in_force(registry)
        settings.register_authoring(registry)
    else:
        runner_wiring.register_settings_in_force_absent(registry)
        settings.register_authoring_absent(registry)
    status.register_host_infrastructure(registry, stores.invariants)
    runner_wiring.register_hosted_runners(registry)
    host_legacy.register_hosted_runners(registry, store_hosts=store_hosts, registered=registered)
    host_legacy.register_host_app(registry)
    host_legacy.register_host_settings_application(registry, settings_in_force=settings_in_force)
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
    hub.HttpHostHubClient | None,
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
    tick_in_force: HostTickInForce[SubscriptionDeclaration],
    roster: IAttemptLaneRoster,
    host_config: HostConfig,
    settings_in_force: bool,
    store_hosts: bool,
    extend: Callable[[LegacyRegistry], None] | None = None,
    extra_values: ScopeValues | None = None,
) -> OwnedChild:
    """Open and eagerly acquire the host scope before assembling the legacy host.

    The caller transfers this owner to the host and closes it after all runner scopes; ``settings_in_force``
    registers the settings in force and authoring, else absent.
    """
    registry = LegacyRegistry()
    runner_wiring.register_infrastructure_contexts(registry)
    register_host_infrastructure(
        registry, registered=bool(hub_options.token), settings_in_force=settings_in_force, store_hosts=store_hosts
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
            supply(port(HostTickInForce[SubscriptionDeclaration]), tick_in_force),
            supply(port(IAttemptLaneRoster), roster),
            *(extra_values.items if extra_values is not None else ()),
        )
    )
    owner = build_container(registry, HOST_LIFETIMES, owner=HOST_OWNER, values=values)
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


def register_host(registry: LegacyRegistry) -> None:
    """Declare the existing borrowed-host runner graph."""
    usage_limits = host_legacy.register_legacy_host(registry)
    process.register_borrowed_process_probe(registry)
    tracing.register_borrowed_runner_export(registry)
    register_runner_store_graph(registry)
    register_runner_child_graph(registry)
    throttle.register(registry, usage_limits)


class _AttachedRoots:
    """Serialize attachment and teardown of independent sets sharing a process scope."""

    def __init__(self, owner: OwnedChild, reference: host_legacy.LegacyHostRef) -> None:
        self.owner = owner
        self.reference = reference
        self.sets: list[HostRunnerSet[Any, Any]] = []
        self.closed = False
        self.owner_claimed = False
        self.condition = threading.Condition(reference.roots_lock)
        self.closing: dict[int, int] = {}
        self.closing_sets: dict[int, HostRunnerSet[Any, Any]] = {}
        self.owner_closing: int | None = None
        self.deferred_owner: int | None = None

    def close(self, only: HostRunnerSet[Any, Any] | None = None) -> None:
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


#: Built as a runner child opens: no request builds its identity on the loop, and a bad entry fails the opening.
RUNNER_EAGER: tuple[type[Any], ...] = (
    RunnerIdentityHolder,
    HarnessSets,
    IHarnessKnownRegistry,
    IHarnessSelfTestRegistry,
    FlagsHolder,
    RunnerProcess,
)


def _child_values(compose: RunnerCompose | None) -> ScopeValues:
    """What each runner child is opened with beyond its :class:`BuiltRunner`: its trace export's options."""
    runner_compose = compose if compose is not None else RunnerCompose()
    options = RunnerTraceOptions(runner_compose.environment(), runner_compose.trace_exporter)
    return ScopeValues((supply(port(RunnerTraceOptions), options),))


@collaborator
@dataclass(frozen=True)
class HostRoot[W: IWiredRunner, R: IRunnerResume]:
    """The host's open process scope and the runner set that owns the runner scopes beneath it."""

    owner: OwnedChild
    runners: HostRunnerSet[W, R]
    owns_owner: bool = True
    _attached: _AttachedRoots | None = field(default=None, repr=False, compare=False)

    @classmethod
    def attach(
        cls,
        owner: OwnedChild,
        host: HostProcess,
        host_config: HostConfig,
        *,
        compose: RunnerCompose | None = None,
        eager: Sequence[type[Any]] = RUNNER_EAGER,
        owns_owner: bool = False,
    ) -> HostRoot[W, R]:
        """Attach the assembled host to the already-open process scope and bind its runner children. ``host_config``
        is the one the scope was opened with; any other is refused."""
        reference = owner.resolver.get(host_legacy.LegacyHostRef)
        with reference.roots_lock:
            attached = cast("_AttachedRoots | None", reference.roots)
            if attached is not None and attached.closed:
                raise RuntimeError("the host roots are closed")
            if attached is not None and owns_owner and attached.owner_claimed:
                raise RuntimeError("the host scope already has an owning root")
            if attached is None:
                attached = _AttachedRoots(owner, reference)
                reference.roots = attached
            try:
                return cls._attach_locked(
                    owner, host, host_config, reference, attached, compose=compose, eager=eager, owns_owner=owns_owner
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
        reference: host_legacy.LegacyHostRef,
        attached: _AttachedRoots,
        *,
        compose: RunnerCompose | None,
        eager: Sequence[type[Any]],
        owns_owner: bool,
    ) -> HostRoot[W, R]:
        if owner.resolver.get(HostConfig) is not host_config:
            raise ValueError("the root's host config is not the one its host was built from")
        # The reference lock covers both registration and shutdown.
        already_attached = reference.host is not None
        reference.attach(host)
        runners = cast(
            "HostRunnerSet[W, R]",
            host_legacy.legacy_runner_set(host) if already_attached else owner.resolver.get(HostRunnerSet[Any, Any]),
        )
        runner_compose = compose if compose is not None else RunnerCompose()
        runners.bind(
            owner,
            eager=eager,
            child_values=ScopeValues(
                (supply(port(RunnerCompose), runner_compose), *_child_values(runner_compose).items)
            ),
        )
        if owns_owner:
            attached.owner_claimed = True
            host.infrastructure_transferred = True
        attached.sets.append(runners)
        host.root_close = attached.close
        return cls(owner, runners, owns_owner, attached)

    @classmethod
    def open(
        cls,
        registry: LegacyRegistry,
        host: HostProcess,
        host_config: HostConfig,
        *,
        compose: RunnerCompose | None = None,
        eager: Sequence[type[Any]] = (),
    ) -> HostRoot[W, R]:
        """Open the validated graph ``registry`` declares over the borrowed ``host`` and the ``host_config`` and
        ``compose`` options its runners are composed from, and bind the runner set to open children beneath it;
        ``eager`` are the runner types built when a child opens. ``registry`` already holds :func:`register_host`'s
        keys."""
        infrastructure = host.infrastructure.resolver
        values = ScopeValues(
            (
                supply(port(HostProcess), host),
                supply(port(HostConfig), host_config),
                supply(port(RunnerCompose), compose if compose is not None else RunnerCompose()),
                supply(port(IClock), host.clock),
                supply(port(HostStores), host.host_stores),
                supply(port(tzinfo), host.zone),
                supply(port(HostRegistrationHolder), host.host_registration),
                host_resources.borrowed_engine(host.engine),
                supply(port(IWriteSubscriptionUsageLimitRepository), host.host_stores.usage_limits),
                supply(port(ReadinessService), host.readiness),
                supply(port(HubTokens), host.hub_tokens),
                supply(port(FlagRegistry), host.flag_registry),
                supply(port(cast("type[EventBroker | None]", EventBroker | None)), host.events),
                supply(port(IPlatformTracing), host.platform_tracing),
                supply(port(hosting.RetirementNotices), host.retirements),
                supply(port(IWriteHostedRunnerRepository), host.host_stores.hosted_runners),
                supply(port(process.IChildProcesses), host.children),
                supply(port(LinuxProcessProbe), host.process),
                supply(port(IMonotonicClock), host.monotonic_clock),
                supply(port(HostWorkspaces), infrastructure.get(HostWorkspaces)),
                supply(port(HostTickInForce[SubscriptionDeclaration]), host.tick_in_force),
                supply(port(TelemetryReceiver), host.telemetry_receiver),
                supply(port(ToolProfileHolder), host.tool_profile),
                supply(port(HostSettingsReader), infrastructure.get(HostSettingsReader)),
                supply(
                    port(cast("type[HostSettingsInForce | None]", HostSettingsInForce | None)),
                    infrastructure.get(HostSettingsInForce | None),
                ),
                supply(port(RunnerTraceExportFactory), infrastructure.get(RunnerTraceExportFactory)),
            )
        )
        owner = build_container(registry, HOST_LIFETIMES, owner=HOST_OWNER, values=values)
        try:
            runners = cast("HostRunnerSet[W, R]", owner.resolver.get(HostRunnerSet))
            runners.bind(owner, eager=eager, child_values=_child_values(compose))
        except BaseException as failure:
            try:
                owner.close()
            except Exception as cleanup:  # the opening failure is the one reported
                failure.add_note(f"closing the process scope after it also failed: {cleanup!r}")
            raise
        return cls(owner, runners)

    @classmethod
    def serving(
        cls,
        host: HostProcess,
        host_config: HostConfig,
        *,
        compose: RunnerCompose | None = None,
        registry: LegacyRegistry | None = None,
        owns_infrastructure: bool = False,
    ) -> HostRoot[W, R]:
        """The serving root over ``host``: ``registry``, else :func:`register_host`'s graph, each runner child
        composing its runner as it opens, so a bad entry fails the child's opening."""
        if registry is None:
            return cls.attach(host.infrastructure, host, host_config, compose=compose, owns_owner=owns_infrastructure)
        return cls.open(registry, host, host_config, compose=compose, eager=RUNNER_EAGER)

    def close(self) -> None:
        """Close every runner the set holds, then the process scope, attempting the second when the first fails."""
        if self._attached is not None:
            self._attached.close(None if self.owns_owner else self.runners)
            return
        if self.owns_owner and self.runners.active_on_this_thread():
            raise RuntimeError("cannot close the host scope from an active runner operation")
        if not self.owns_owner:
            self.runners.close_all()
            return
        try:
            self.runners.close_all()
        except BaseException as failure:
            try:
                self.owner.close()
            except BaseException as cleanup:
                failure.add_note(f"closing the process scope after it also failed: {cleanup!r}")
            raise
        else:
            self.owner.close()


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
    registry: LegacyRegistry | None = None,
) -> OpenedHost:
    """:meth:`HostRoot.serving` over ``host`` and a child beneath it for each of ``runners``, composed under
    ``compose`` and held among the host's runners. The opened host owns ``host``: a failure closes what opened, then
    ``host``."""
    closing = contextlib.ExitStack()
    try:
        closing.callback(host.close)
        ids = {runner.runner_id for runner in host.runners}
        for built in runners:
            if built.id in ids:
                raise RuntimeError(f"runner {built.id}: already held by the host")
            ids.add(built.id)
        root = HostRoot[Any, Any].serving(
            host, host_config, compose=compose, registry=registry, owns_infrastructure=True
        )
        closing.callback(root.close)
        children: list[OwnedChild] = []
        composed: list[RunnerProcess] = []
        with root.runners.reserve_batch([built.id for built in runners]) as claims:
            for built in runners:
                runner, child = root.runners.open_composed(built, reservation=claims[built.id])
                closing.callback(root.runners.close_graph, runner, child)
                children.append(child)
                composed.append(runner)
        host.runners = (*host.runners, *composed)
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


def open_standalone(host_config: HostConfig, built: BuiltRunner, **options: Unpack[StandaloneOptions]) -> OpenedHost:
    """A host of one for ``built``, from its config, and the host root opened over it with ``built``'s child beneath
    it, for the standalone commands that drive one runner. The runner is composed with no settings reader unless
    ``settings`` asks for one, over the host's reader, which reads over ``host_config``."""
    environ = options.get("environ")
    host = build_host_of_one(
        built.config,
        host_config,
        clock=SystemClock(),
        events=options.get("events"),
        environ=environ,
        platform_tracing=options.get("platform_tracing"),
        received_telemetry=options.get("received_telemetry"),
        host_token=options.get("host_token", ""),
        monotonic_clock=options.get("monotonic_clock"),
    )
    selection = options.get("selection")
    compose = RunnerCompose(
        publish=frozenset({built.id}) if options.get("publish_bundle", False) else frozenset(),
        bundles={built.id: options.get("bundle")},
        selections={built.id: selection} if selection is not None else {},
        environ=environ,
        trace_exporter=options.get("trace_exporter"),
        settings=options.get("settings", False),
    )
    return open_host(host, host_config, (built,), compose=compose)


def open_host_free(
    config: RunnerConfig,
    runners: HostRunnerRegistry,
    *,
    clock: IClock,
    readiness: ReadinessService | None,
    host_invariants: status.HostInvariantCheck | None,
    hub_client: AppHubClient,
    retry_clock: IMonotonicClock,
    jti_cache: IJtiCache | None,
    identity: ICurrentRunnerIdentity | None,
    host_registration: ICurrentHostRegistration | None,
    host_identity: ICurrentHostIdentity | None,
    served_workspaces: HostServedWorkspaces,
    declared_subscriptions: HostDeclaredSubscriptions,
    hub_tokens: HubTokens | None,
    host_stores: HostReadStores | None,
    events: EventBroker | None,
    telemetry_receiver: TelemetryReceiver | None,
    flags: Flags,
    host_stepper: HostPassStepper | None,
) -> OwnedChild:
    """The graph an app built without a host root serves from: its app services over the values it is handed, and
    each host service it is not handed declared absent."""
    registry = RecordingRegistry()
    host_legacy.register_borrowed_app(registry)
    host_legacy.register_borrowed_host_stepper(registry, handed=host_stepper is not None)
    auth.register_borrowed_jti_cache(registry)
    throttle.register_absent(registry)
    settings.register_authoring_none(registry)
    runner_wiring.register_host_settings_absent(registry)
    values = ScopeValues(
        (
            supply(port(RunnerConfig), config),
            supply(port(IClock), clock),
            supply(port(cast("type[ReadinessService | None]", ReadinessService | None)), readiness),
            supply(
                port(cast("type[status.HostInvariantCheck | None]", status.HostInvariantCheck | None)), host_invariants
            ),
            supply(port(BorrowedRunners), BorrowedRunners(runners)),
            supply(port(AppHubClient), hub_client),
            supply(port(HubRetryClock), HubRetryClock(retry_clock)),
            supply(port(cast("type[IJtiCache | None]", IJtiCache | None)), jti_cache),
            supply(port(cast("type[ICurrentRunnerIdentity | None]", ICurrentRunnerIdentity | None)), identity),
            supply(
                port(cast("type[ICurrentHostRegistration | None]", ICurrentHostRegistration | None)), host_registration
            ),
            supply(port(cast("type[ICurrentHostIdentity | None]", ICurrentHostIdentity | None)), host_identity),
            supply(port(HostServedWorkspaces), served_workspaces),
            supply(port(HostDeclaredSubscriptions), declared_subscriptions),
            supply(port(cast("type[HubTokens | None]", HubTokens | None)), hub_tokens),
            supply(port(cast("type[HostReadStores | None]", HostReadStores | None)), host_stores),
            supply(port(cast("type[EventBroker | None]", EventBroker | None)), events),
            supply(port(cast("type[TelemetryReceiver | None]", TelemetryReceiver | None)), telemetry_receiver),
            supply(port(Flags), flags),
            *((supply(port(HostPassStepper), host_stepper),) if host_stepper is not None else ()),
        )
    )
    return build_container(registry, HOST_LIFETIMES, owner=HOST_OWNER, values=values)
