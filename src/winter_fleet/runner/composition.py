"""The runner host, runner process and store composition root.

It names no ``runner/store/internal/`` adapter: runner stores come from the store wiring, and every other collaborator
takes a Protocol seam or the :class:`~winter_fleet.runner.stores.RunnerStores` bundle."""

from __future__ import annotations

import functools
import os
import secrets
import socket
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, cast

import httpx2

from winter_fleet.foundation.clock import (
    ControlledClock,
    IClock,
    IMonotonicClock,
    SystemMonotonicClock,
    resolve_clock,
)
from winter_fleet.foundation.flags import FlagRegistry, resolve_flags
from winter_fleet.foundation.forwarded import TrustedProxies
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.platform_tracing.handle import (
    IPlatformTracing,
)
from winter_fleet.foundation.registry.interface import Lifetime, ScopeClosed, ServiceAbsent, port
from winter_fleet.foundation.registry.internal.recording import RecordingRegistry, Rewrites
from winter_fleet.foundation.registry.scopes import OwnedChild, ScopeValues, open_child, supply
from winter_fleet.foundation.roles import collaborator
from winter_fleet.foundation.store.readiness import Readiness, ReadinessService
from winter_fleet.foundation.store.status import IStoreStatusReader
from winter_fleet.foundation.trace_export.exporter import ITraceExporter
from winter_fleet.foundation.trace_export.settings import TracingSettings
from winter_fleet.runner.api.app_roles import (
    AppHubClient,
    ArchivedTranscriptClient,
    BorrowedRunners,
    HostDeclaredSubscriptions,
    HostServedWorkspaces,
    HubProxyClient,
    HubRetryClock,
    ServedRunnerConfig,
    ServedRunnerName,
    ServedRunnerView,
    ServedRunnerViews,
    SessionSecret,
)
from winter_fleet.runner.api.federation import (
    FederationSettings,
    HostSignInClient,
    ISignInClient,
    RunnerSignInClient,
)
from winter_fleet.runner.api.hub_proxy import HubProxies
from winter_fleet.runner.api.wiring import (
    HostRunnerRegistry,
    RunnerRegistry,
    ServedRunner,
    ServedRunners,
    ServedWorkspace,
)
from winter_fleet.runner.auth.hub_auth_mode import IHubAuthMode
from winter_fleet.runner.auth.internal.http_hub_auth_mode import HttpHubAuthMode
from winter_fleet.runner.auth.internal.http_jwks_cache import JwksCache
from winter_fleet.runner.auth.internal.http_sign_in_confirmer import HttpSignInConfirmer, ISignInCredential
from winter_fleet.runner.auth.jwks_cache import IJwksCache
from winter_fleet.runner.auth.session import SessionLength
from winter_fleet.runner.auth.sign_in_checks import (
    IHubAnswers,
    ISignInConfirmer,
    NoHubAnswers,
)
from winter_fleet.runner.auth.tokens import IWriteTokenRepository
from winter_fleet.runner.config import (
    RunnerConfig,
    SubscriptionDeclaration,
)
from winter_fleet.runner.config_keys import HOST_REGISTRY
from winter_fleet.runner.environments.repository import IReadEnvironmentRepository
from winter_fleet.runner.environments.workspaces import (
    HostWorkspaces,
    IWorkspaceEntries,
    IWorkspaceSpawnRoots,
)
from winter_fleet.runner.events.broker import EventBroker, RunnerEventPublisher
from winter_fleet.runner.events.publisher import IRunnerEventPublisher
from winter_fleet.runner.harness.binding_selection import BindingSelection, CachedVersionProbe, select_recovery_bindings
from winter_fleet.runner.harness.bundle import BundleSnapshot
from winter_fleet.runner.harness.capability_snapshot import BinaryVersionCache, HarnessVersionCache, default_harness_id
from winter_fleet.runner.harness.harness_set import HarnessAssemblyInputs, HarnessAssemblyKey, HarnessSet, HarnessSets
from winter_fleet.runner.harness.health_cache import HarnessHealthCache
from winter_fleet.runner.harness.internal.binary_identity import ToolBinaryIdentity
from winter_fleet.runner.harness.internal.bundle_publisher import bundle_source_identity
from winter_fleet.runner.harness.internal.committed_corpus import CommittedCorpus
from winter_fleet.runner.harness.internal.version_probe import VersionProbe
from winter_fleet.runner.harness.registry import (
    HarnessRegistry,
)
from winter_fleet.runner.harness.selftest_result import IWriteSelfTestResultRepository
from winter_fleet.runner.harness.wiring import (
    HarnessSections,
    HarnessSettings,
    build_production_harnesses,
    bundle_composition_inputs,
    combined_telemetry_plan,
    configured_tiers,
    declared_telemetry_names,
    harness_families,
    publish_harness_bundle,
    select_harness_bindings,
)
from winter_fleet.runner.host_config import BuiltRunner, HostConfig, RunnerEntry
from winter_fleet.runner.host_layout import (
    HostLayout,
)
from winter_fleet.runner.host_pass import host_pass_stepper
from winter_fleet.runner.host_records.ports import IWriteHostSubscriptionRecords, IWriteHostWorkspaceRecords
from winter_fleet.runner.host_records_live import (
    HostRecordsReconcile,
    credential_renewal_pass,
    external_usage_sample_pass,
)
from winter_fleet.runner.host_settings_reader import (
    HostSettingsInForce,
    HostSettingsReader,
)
from winter_fleet.runner.hosted_runner_service import hosted_runner_service
from winter_fleet.runner.hosting.model import HaltedRunner, RunnerProcess
from winter_fleet.runner.hosting.ports import (
    IAdmittedRunners,
    IHostedRunnerSource,
    IHostRunnerHub,
    IReadHostedRunnerRepository,
    IReadRunnerNames,
    IRunnerChildren,
    IWriteAdmittedHubToken,
    IWriteHostedRunnerRepository,
)
from winter_fleet.runner.hosting.reconcile import (
    HostRunnerReconcile,
    HostRunnerRoster,
    HostRunnerSet,
    RunnerStartFailures,
)
from winter_fleet.runner.hosting.retirement import RetirementNotices
from winter_fleet.runner.hosting.service import HostedRunnerService
from winter_fleet.runner.hub.client import ITokenIdentityReader
from winter_fleet.runner.hub.flags import FlagsHolder
from winter_fleet.runner.hub.held_token import HubTokenHolder, ICurrentHubToken, IHubTokenSource
from winter_fleet.runner.hub.host_identity import ICurrentHostIdentity
from winter_fleet.runner.hub.host_options import HostHubOptions
from winter_fleet.runner.hub.host_registration import (
    HostRegistration,
    HostRegistrationHolder,
    ICurrentHostRegistration,
    IRunnerRetirements,
    IWatchRetiredRunner,
)
from winter_fleet.runner.hub.identity import (
    HubRunnerBinding,
    ICurrentIdentityVerdict,
    ICurrentRunnerIdentity,
    IdentityVerdictHolder,
    IIdentityOnContact,
    RunnerIdentity,
    RunnerIdentityHolder,
    live_runner_name,
)
from winter_fleet.runner.hub.identity_service import RetiredRunnerWatch
from winter_fleet.runner.hub.internal.http_hub import (
    HeldTokenAuth,
    HttpHubClient,
    RunnerIdentityTransport,
)
from winter_fleet.runner.hub.outbound_buffer import IReadOutboundRepository, IWriteOutboundRepository
from winter_fleet.runner.hub.sealed_tokens import (
    HubTokens,
    IWriteHubTokenRepository,
    RunnerHubTokenSource,
    StoredToken,
    StoredTokenState,
)
from winter_fleet.runner.hub.verified import VerifiedHubClient
from winter_fleet.runner.leases.activity import LocalLeaseService
from winter_fleet.runner.leases.asks import IReadAskRepository
from winter_fleet.runner.leases.chunk_hold import IReadChunkHolds
from winter_fleet.runner.leases.elicitation import IReadElicitationRepository, IWriteElicitationRepository
from winter_fleet.runner.leases.escalations import IReadEscalationRepository
from winter_fleet.runner.leases.git_commit_declaration import IReadGitCommitDeclarationRepository
from winter_fleet.runner.leases.liveness import IReadLeaseLivenessRepository
from winter_fleet.runner.leases.operator_requests import (
    IWriteAttachmentRepository,
    IWriteRequeueRepository,
)
from winter_fleet.runner.leases.overload import IReadOverloadRepository
from winter_fleet.runner.leases.record import IReadChunkLeaseRepository
from winter_fleet.runner.lifecycle.identity_check import ProxyIdentityCheck
from winter_fleet.runner.lifecycle.judgement.git_commit_declaration import (
    GitCommitDeclarationService,
    IWriteGitCommitDeclarationRepository,
)
from winter_fleet.runner.lifecycle.judgement.internal.elicitation_files import ElicitationFiles
from winter_fleet.runner.lifecycle.registration import ISeedRunnerSettings
from winter_fleet.runner.lifecycle.takeover import (
    IReadTakeoverRepository,
    IWriteTakeoverRepository,
    TakeoverHeldReads,
    TakeoverService,
)
from winter_fleet.runner.loop.host_tick import HostTick, HostTickInForce
from winter_fleet.runner.loop.step_passes import HostPassStepper
from winter_fleet.runner.marks.images import MarkImages
from winter_fleet.runner.operator.attachments import AttachmentService
from winter_fleet.runner.operator.requeue import RequeueService
from winter_fleet.runner.process.child_env import IToolProfile, ToolProfileHolder
from winter_fleet.runner.process.child_processes import IChildProcesses
from winter_fleet.runner.process.internal.linux_process_probe import LinuxProcessProbe
from winter_fleet.runner.public_origins import HubOrigin
from winter_fleet.runner.runtime import migration_runner
from winter_fleet.runner.selftest.internal.subprocess_scratch_git import SubprocessScratchGit
from winter_fleet.runner.selftest.service import SelfTestService
from winter_fleet.runner.settings.authoring import HostSettingsApplication, HostSettingsRecords, RunnerSettingsAuthoring
from winter_fleet.runner.settings.ports import (
    IHeldSettingsRecords,
    IWakeDrivers,
    IWriteHostSettings,
    IWriteRunnerSettings,
)
from winter_fleet.runner.settings_reader import HostApplyJudge, RunnerSettingsReader
from winter_fleet.runner.status.view import RunnerStatusService
from winter_fleet.runner.store.runner_bound import RunnerStoreBinding
from winter_fleet.runner.store.runner_guard import install_runner_guard
from winter_fleet.runner.subscriptions.bindings import ISubscriptionBindings
from winter_fleet.runner.throttle.floor_clear import RunnerFloorClearService
from winter_fleet.runner.throttle.usage_limits import (
    IWriteRunnerUsageLimitRepository,
    IWriteSubscriptionUsageLimitRepository,
)
from winter_fleet.runner.tracing.received_export import (
    IReceivedTelemetryExport,
)
from winter_fleet.runner.tracing.receiving import ReceiverTracing, ReceiverTracingInForce, TelemetryReceiver
from winter_fleet.runner.tracing.replay import ReplayTracingConfig
from winter_fleet.runner.tracing.repository import IReadLeaseTraces
from winter_fleet.runner.tracing.status import LeaseTraceStatusReader
from winter_fleet.runner.transactions import IHostTransactions, IRunnerLockOwner, IRunnerReadUnits, IRunnerTransactions
from winter_fleet.runner.transcripts.internal.harness_transcript_repositories import HarnessTranscriptRepositories
from winter_fleet.runner.transcripts.internal.http_archived_transcript_repository import (
    HttpArchivedTranscriptRepository,
)
from winter_fleet.runner.transcripts.ledger import IReadTranscriptLedgerRepository
from winter_fleet.runner.transcripts.service import TranscriptService
from winter_fleet.runner.usage.external_usage_sample import IRunnerAttemptRecords, IRunnerEventPublishers
from winter_fleet.runner.usage.repository import (
    IWriteExternalUsageAttemptRepository,
    IWriteExternalUsageRepository,
    IWriteHostLaneRepository,
)
from winter_fleet.wire.auth import IDP_DISABLED
from winter_fleet.wire.sign_in import SIGN_IN_ENDED

#: A test root's replacements over a recorded graph, applied before it is validated.
type RegistryOverrides = Callable[[RecordingRegistry], Rewrites]


def _receiver_tracing(host: HostConfig | RunnerConfig) -> ReceiverTracing:
    return ReceiverTracing(
        worker_programs=host.tracing.worker_programs,
        harness_telemetry=host.tracing.harness_telemetry,
        mapped_services=host.tracing.worker_program_services,
    )


@collaborator
@dataclass
class HostProcess:
    """The host's lifecycle: the process scope it owns and its close bookkeeping. Stop every serving thread before
    closing; runner children close before the process scope."""

    infrastructure: OwnedChild = field(repr=False)
    infrastructure_transferred: bool = field(default=False, repr=False)
    root_close: Callable[[], None] | None = field(default=None, repr=False)

    def close(self) -> None:
        if self.infrastructure_transferred:
            return
        if self.root_close is not None:
            self.root_close()
            return
        self.infrastructure.close()


@dataclass(frozen=True)
class HostReadiness(ReadinessService):
    """The store's readiness with the host's halted runners named in its detail. ``ready`` keeps meaning the store's: a
    halted runner is the host's to report, not a reason it cannot serve."""

    #: The host's halted runners as each evaluation finds them, so a runner whose retried start succeeds stops being
    #: named and one whose later start fails starts being.
    halted: Callable[[], Sequence[HaltedRunner]] = tuple

    def evaluate(self) -> Readiness:
        readiness = super().evaluate()
        halted = [runner.describe() for runner in self.halted()]
        if not halted:
            return readiness
        detail = "; ".join(filter(None, (readiness.detail, *halted)))
        return replace(readiness, detail=detail)


def host_readiness(reader: IStoreStatusReader, config: RunnerConfig, roster: HostRunnerRoster) -> HostReadiness:
    """The store's readiness against this build's head revision, naming the roster's halted runners."""
    head = migration_runner(config).script_head()
    return HostReadiness(reader=reader, expected_revision=head, halted=roster.halted_runners)


def bound_spawn_roots(config: RunnerConfig, workspaces: IWorkspaceSpawnRoots) -> tuple[str, ...]:
    """The distinct spawn roots of the workspaces ``config``'s runner binds — what its health probes and
    ambient-conflict checks run over."""
    return tuple(dict.fromkeys(workspaces.spawn_root(workspace.id) for workspace in config.bound_workspaces))


#: How long the runner's shutdown waits for buffered platform spans to leave.
PLATFORM_TRACING_SHUTDOWN_SECONDS = 3.0


def held_hub_token(
    config: RunnerConfig, token: StoredToken | None = None, source: IHubTokenSource | None = None
) -> HubTokenHolder:
    """The token the runner started with — its stored-token outcome, else the row ``source`` holds now, else
    ``config``'s token — taken up again from ``source`` whenever the row's revision moves."""
    if token is not None and token.state is not StoredTokenState.ABSENT:
        return HubTokenHolder.of(token, source)
    held = HubTokenHolder(config.hub_token, source=source)
    held.refresh()
    return held


def runner_hub_binding(built: BuiltRunner) -> HubRunnerBinding:
    """The runner a child's hub collaborators answer for: its hosted row's id, never the host file's."""
    return HubRunnerBinding(built.id)


def runner_identity_verdict(built: BuiltRunner) -> IdentityVerdictHolder:
    return IdentityVerdictHolder(_identity_remedy(built.config, built.id))


def runner_hub_token(built: BuiltRunner, source: RunnerHubTokenSource) -> HubTokenHolder:
    return held_hub_token(built.config, built.token, source)


def _instrumented(client: httpx2.Client, tracing: IPlatformTracing, what: str) -> httpx2.Client:
    """``client`` instrumented, closed if instrumenting it fails."""
    try:
        tracing.instrument_client(client)
    except BaseException as failure:
        try:
            client.close()
        except BaseException as cleanup:
            failure.add_note(f"closing the {what} after instrumentation also failed: {cleanup!r}")
        raise
    return client


def runner_identity_client(built: BuiltRunner, token: HubTokenHolder, tracing: IPlatformTracing) -> httpx2.Client:
    """This runner's own identity client: the host tick's watch reads on its thread, so no loop or app client is
    shared. The held token is read per request."""
    client = httpx2.Client(base_url=built.config.hub_url, timeout=_HOST_HUB_TIMEOUT_SECONDS, auth=HeldTokenAuth(token))
    return _instrumented(client, tracing, "identity client")


def open_runner_identity_transport(
    built: BuiltRunner, token: HubTokenHolder, tracing: IPlatformTracing
) -> Iterator[RunnerIdentityTransport]:
    """:func:`runner_identity_client`, closed with the runner's child."""
    client = runner_identity_client(built, token, tracing)
    try:
        yield RunnerIdentityTransport(client)
    finally:
        client.close()


def runner_flags(built: BuiltRunner, flags: FlagRegistry) -> FlagsHolder:
    """This runner's ``runner`` flags resolved at the host's overrides."""
    return FlagsHolder(resolve_flags(flags, "runner", built.config.flags).flags)


def runner_events(broker: EventBroker | None, binding: HubRunnerBinding) -> IRunnerEventPublisher | None:
    return RunnerEventPublisher.over(broker, binding.runner_id)


@collaborator
@dataclass(frozen=True)
class RunnerCompose:
    """What a host composes each runner child with beyond its :class:`BuiltRunner`, for the host's lifetime; the
    per-runner options are keyed by runner id."""

    #: The runners whose harness bundle is published — the boot's; a later reconcile's start publishes none.
    publish: frozenset[str] = frozenset()
    bundles: Mapping[str, BundleSnapshot | None] = field(default_factory=dict[str, BundleSnapshot | None])
    selections: Mapping[str, BindingSelection] = field(default_factory=dict[str, BindingSelection])
    #: Decides whether tracing is enabled.
    environ: Mapping[str, str] | None = None
    #: Replaces the OTLP binding an enabled sweep would build.
    trace_exporter: ITraceExporter | None = None
    #: Whether each runner gets its settings reader and seed.
    settings: bool = True

    def environment(self) -> Mapping[str, str]:
        """The environment that decides whether tracing is enabled: ``environ``, else the process's."""
        return os.environ if self.environ is None else self.environ


def build_host_process(
    host: HostConfig,
    *,
    halted: Sequence[HaltedRunner] = (),
    events: EventBroker | None = None,
    environ: Mapping[str, str] | None = None,
    platform_tracing: IPlatformTracing | None = None,
    received_telemetry: IReceivedTelemetryExport | None = None,
    trace_platform: bool = False,
    tcp_socket: socket.socket | None = None,
    monotonic_clock: IMonotonicClock | None = None,
    extend: Callable[[RecordingRegistry], None] | None = None,
    extra_values: ScopeValues | None = None,
    overrides: RegistryOverrides | None = None,
    store_hosts: bool = False,
) -> HostProcess:
    """The host graph from its file, with no runner yet, its records reconciled; ``halted`` it keeps to report.
    ``trace_platform`` builds the tracing handles config and ``environ`` decide, else the given ones are used.
    ``tcp_socket`` is a listener already bound at the port; ``monotonic_clock`` defaults to the system's. With
    ``store_hosts``, the host's tick starts each runner its store comes to host. ``overrides`` replaces the graph's
    registrations before it is validated. Disposes partial resources on failure."""
    graph = _build_host_graph(
        host.host_view(),
        host_config=host,
        settings_in_force=True,
        store_hosts=store_hosts,
        subscriptions=host.subscriptions,
        events=events,
        environ=environ,
        clock=resolve_clock(os.environ if environ is None else environ),
        monotonic_clock=monotonic_clock or SystemMonotonicClock(),
        platform_tracing=platform_tracing,
        received_telemetry=received_telemetry,
        trace_platform=trace_platform,
        host_token=host.host_token.value,
        tcp_socket=tcp_socket,
        extend=extend,
        extra_values=extra_values,
        overrides=overrides,
    )
    try:
        resolver = graph.infrastructure.resolver
        reader = resolver.get(HostSettingsReader)
        in_force = resolver.get(HostSettingsInForce)
        records = resolver.get(HostRecordsReconcile | None)
        if resolver.get(ReadinessService).evaluate().ready:
            effective = in_force.take()
            # Before any runner resumes: a retired workspace's provider releases what it holds.
            if records is not None and in_force.taken is not None:
                records.run(effective, in_force.taken)
        # Host entries read on use: each worker export is admitted under the host record's current revision.
        resolver.get(ReceiverTracingInForce).hold(reader.live(_receiver_tracing))
        resolver.get(SessionLength).hold(reader.live(lambda config: config.auth.session_seconds))
        resolver.get(HostRunnerRoster).halted = tuple(halted)
        return graph
    except BaseException as failure:
        try:
            graph.close()
        except BaseException as cleanup:
            failure.add_note(f"closing the host after initialization also failed: {cleanup!r}")
        raise


def build_host_of_one(
    config: RunnerConfig,
    host_config: HostConfig,
    *,
    clock: IClock,
    events: EventBroker | None = None,
    environ: Mapping[str, str] | None = None,
    platform_tracing: IPlatformTracing | None = None,
    received_telemetry: IReceivedTelemetryExport | None = None,
    host_token: str = "",
    monotonic_clock: IMonotonicClock | None = None,
    defer_token_keys: bool = False,
    extend: Callable[[RecordingRegistry], None] | None = None,
    extra_values: ScopeValues | None = None,
) -> HostProcess:
    """The host a standalone command builds for one runner, from that runner's ``config``, with no runner on it yet;
    its settings reader reads over ``host_config``, and it holds no settings in force but the reconcile of its records.
    ``host_token`` is the host's own credential. The other arguments are :func:`build_host_process`'s."""
    return _build_host_graph(
        config,
        host_config=host_config,
        settings_in_force=False,
        store_hosts=False,
        records_reconcile=True,
        defer_token_keys=defer_token_keys,
        subscriptions=config.subscriptions,
        events=events,
        environ=environ,
        clock=clock,
        monotonic_clock=monotonic_clock or SystemMonotonicClock(),
        platform_tracing=platform_tracing,
        received_telemetry=received_telemetry,
        trace_platform=False,
        host_token=host_token,
        extend=extend,
        extra_values=extra_values,
    )


@collaborator
@dataclass(frozen=True)
class ScopedRunnerChildren:
    """Runner children opened beneath the borrowed ``parent``, each building ``eager`` as it opens."""

    parent: OwnedChild
    eager: tuple[Any, ...] = ()
    values: ScopeValues = field(default_factory=ScopeValues)

    def open(self, built: BuiltRunner) -> OwnedChild:
        return open_child(
            self.parent,
            lifetime=Lifetime.RUNNER,
            owner=built.id,
            values=ScopeValues((supply(port(BuiltRunner), built), *self.values.items)),
        )

    def build_eager(self, child: OwnedChild, composed: Callable[[RunnerProcess], None]) -> None:
        for dependency_type in self.eager:
            dependency = child.resolver.get(dependency_type)
            if dependency_type is RunnerProcess:
                composed(dependency)

    def compose(self, child: OwnedChild) -> RunnerProcess:
        return child.resolver.get(RunnerProcess)


_runner_children_conforms: type[IRunnerChildren[BuiltRunner]] = ScopedRunnerChildren


class HostAttachments:
    """Which host the process scope's roots attach, and the roots attached so far, under the lock that serializes
    their attachment and teardown."""

    def __init__(self) -> None:
        self.host: HostProcess | None = None
        self.roots_lock = threading.RLock()
        self.roots: object | None = None

    def attach(self, host: HostProcess) -> None:
        if self.host is host:
            return
        if self.host is not None:
            raise RuntimeError("another host is already attached to the process scope")
        self.host = host


def _build_host_graph(
    config: RunnerConfig,
    *,
    host_config: HostConfig,
    settings_in_force: bool,
    store_hosts: bool,
    subscriptions: Sequence[SubscriptionDeclaration],
    events: EventBroker | None,
    environ: Mapping[str, str] | None,
    clock: IClock,
    monotonic_clock: IMonotonicClock,
    platform_tracing: IPlatformTracing | None,
    received_telemetry: IReceivedTelemetryExport | None,
    trace_platform: bool,
    host_token: str = "",
    tcp_socket: socket.socket | None = None,
    records_reconcile: bool = False,
    defer_token_keys: bool = False,
    extend: Callable[[RecordingRegistry], None] | None = None,
    extra_values: ScopeValues | None = None,
    overrides: RegistryOverrides | None = None,
) -> HostProcess:
    """The host's own graph, with no runner on it yet. ``config`` carries the host's keys; its credential renewal
    covers ``subscriptions``. A host holding ``host_token``, its own credential, is registered and reports to its hub.
    ``host_config`` and ``settings_in_force`` are :func:`~winter_fleet.runner.host_root.open_host_infrastructure`'s.
    Flags are ``config``'s load resolution, else — for a config built in code — its registry's defaults under its
    overrides, each ignored override warned of here, once."""
    install_runner_guard()
    from winter_fleet.runner.host_root import open_host_infrastructure
    from winter_fleet.runner.lifecycle.host_lane_drain import HostLaneDrain
    from winter_fleet.runner.tracing.host_options import HostTracingOptions, LentPlatformTracing, LentReceivedTelemetry
    from winter_fleet.runner.wiring import HostRuntimeOptions

    env = os.environ if environ is None else environ
    roster = HostRunnerRoster()
    tick_in_force = HostTickInForce(HostTick(), tuple(subscriptions))
    owner = open_host_infrastructure(
        config,
        clock,
        monotonic_clock,
        HostRuntimeOptions(env, events, tcp_socket, defer_token_keys),
        HostHubOptions(config.hub_url, host_token, roster.current),
        HostTracingOptions(config.tracing, env, declared_telemetry_names(), trace_platform),
        lent_tracing=LentPlatformTracing(platform_tracing),
        lent_telemetry=LentReceivedTelemetry(received_telemetry),
        tick_in_force=tick_in_force,
        roster=roster,
        host_config=host_config,
        settings_in_force=settings_in_force,
        store_hosts=store_hosts,
        records_reconcile=records_reconcile,
        extend=extend,
        extra_values=extra_values,
        overrides=overrides,
    )
    try:
        resolver = owner.resolver
        bindings = resolver.get(ISubscriptionBindings)
        host = HostProcess(infrastructure=owner)
        tick_in_force.hold(
            HostTick(
                registration=resolver.get(HostRegistration | None),
                external_usage_sample=external_usage_sample_pass(
                    subscriptions,
                    bindings=bindings,
                    attempts=resolver.get(IWriteExternalUsageRepository),
                    usage_limits=resolver.get(IWriteSubscriptionUsageLimitRepository),
                    host_lane=resolver.get(IWriteHostLaneRepository),
                    clock=clock,
                    runners=roster.current,
                    runner_attempts=resolver.get(IRunnerAttemptRecords),
                    runner_events=resolver.get(IRunnerEventPublishers),
                    registration=resolver.get(HostRegistrationHolder),
                    transactions=resolver.get(IHostTransactions),
                ),
                lane_drain=resolver.get(HostLaneDrain | None),
                credential_renewal=credential_renewal_pass(
                    subscriptions, resolver.get(IWriteExternalUsageRepository), clock, bindings=bindings
                ),
            ),
            tuple(subscriptions),
        )
        return host
    except BaseException as failure:
        try:
            owner.close()
        except BaseException as cleanup:
            failure.add_note(f"closing the host scope after initialization also failed: {cleanup!r}")
        raise


#: How long one of the host's own hub calls waits — its report bounds the start-up wait before the runners tick.
_HOST_HUB_TIMEOUT_SECONDS = 10.0


def _identity_remedy(config: RunnerConfig, runner_id: str) -> str:
    """What restores a runner whose token resolves to another runner than the one configured, or is refused. The
    command names the runner by id: this is composed as its child opens, and its name can change while it is served."""
    return (
        f"set the token of runner {runner_id} with `winter-fleet runner token set --runner {runner_id}`, "
        f"or correct `[[runner]] id` in {HostLayout(config.root).config_path}"
    )


def harness_assembly_key(inputs: HarnessAssemblyInputs) -> HarnessAssemblyKey:
    """Observe the external identities used by a prospective harness assembly."""
    identities = ToolBinaryIdentity(inputs.worker_env.tool())
    return HarnessAssemblyKey(
        values=(inputs,),
        binary_identities=tuple(
            (section.harness_id, identities.identify(section.binary)) for section in inputs.sections
        ),
        bundle_source_identity=(
            bundle_source_identity(
                inputs.config_dir,
                bundle_composition_inputs(HarnessSections(inputs.sections), autonomy=inputs.autonomy, root=inputs.root),
            )
            if inputs.publish and inputs.config_dir is not None
            else inputs.bundle
        ),
    )


class SpawnerExecutor(ThreadPoolExecutor):
    """The one thread a runner's harnesses spawn their workers from: the kernel parent of each worker."""


def open_spawner_executor() -> Iterator[SpawnerExecutor]:
    """A runner child's spawner, drained of its running work as the child closes."""
    executor = SpawnerExecutor(max_workers=1, thread_name_prefix="winter-fleet-spawner")
    try:
        yield executor
    finally:
        executor.shutdown(wait=True)


def runner_trace_settings(compose: RunnerCompose) -> TracingSettings:
    """Whether OpenTelemetry's own variables enable lease tracing, read once for a runner."""
    return TracingSettings.of(compose.environment())


def runner_replay_tracing(built: BuiltRunner, in_force: HostSettingsInForce | None) -> ReplayTracingConfig:
    """Tracing is the host's: a replay reads the host record in force when it starts, else the runner's own."""
    config = built.config
    if in_force is None:
        return ReplayTracingConfig(lambda: config.tracing)
    return ReplayTracingConfig(lambda: in_force.reader.current().tracing)


class RunnerHarnessAssembly:
    """How one runner's harness sets are assembled from its configuration, over the host's launch seams.

    Store readiness, read as the runner's child opens, gates recovery of retained bindings. A supplied ``selection``
    overrides the first assembly's; ``bzh:pluggable-seams`` owns binding lifetime."""

    def __init__(
        self,
        built: BuiltRunner,
        compose: RunnerCompose,
        *,
        tracing: TracingSettings,
        ready: bool,
        workspaces: HostWorkspaces,
        children: IChildProcesses,
        process: LinuxProcessProbe,
        clock: IClock,
        monotonic_clock: IMonotonicClock,
        platform_tracing: IPlatformTracing,
        executor: SpawnerExecutor,
        lease_records: IReadChunkLeaseRepository,
        selftest_results: IWriteSelfTestResultRepository,
    ) -> None:
        self._runner_id = built.id
        self._tracing = tracing
        self._ready = ready
        self._workspaces = workspaces
        self._children = children
        self._process = process
        self._clock = clock
        self._monotonic_clock = monotonic_clock
        self._telemetry = platform_tracing.enabled
        self._executor = executor
        self._lease_records = lease_records
        self._selftest_results = selftest_results
        self._selection = compose.selections.get(built.id)
        self._environ = tuple(sorted(compose.environment().items()))
        self._first = self._inputs(
            built.config, publish=built.id in compose.publish, bundle=compose.bundles.get(built.id)
        )
        self._version_env = self._first.worker_env.tool()
        self._binary_versions = BinaryVersionCache(ToolBinaryIdentity(self._version_env))

    def _inputs(self, config: RunnerConfig, *, publish: bool, bundle: BundleSnapshot | None) -> HarnessAssemblyInputs:
        settings = replace(config.harness_settings(self._tracing), runner_id=self._runner_id)
        return HarnessAssemblyInputs(
            root=settings.root,
            autonomy=settings.autonomy,
            config_dir=settings.config_dir,
            worker_env=settings.worker_env,
            transcripts_root=settings.transcripts_root,
            sections=settings.sections.sections,
            runner_id=self._runner_id,
            telemetry_enabled=config.tracing.harness_telemetry and self._telemetry,
            runner_environ=self._environ,
            spawn_roots=bound_spawn_roots(config, self._workspaces),
            publish=publish,
            bundle=bundle,
        )

    def first_key(self) -> HarnessAssemblyKey:
        """The key of the set the runner opens with."""
        return harness_assembly_key(self._first)

    def key_for(self, current: RunnerConfig) -> HarnessAssemblyKey:
        """The key a rebuild from ``current`` selects; it publishes as the opening set did."""
        return harness_assembly_key(self._inputs(current, publish=self._first.publish, bundle=self._first.bundle))

    def active_harness_ids(self) -> frozenset[str]:
        """Snapshot the durable sessions needed by the opening assembly."""
        if not self._ready:
            return frozenset()
        return frozenset(
            lease.harness_id
            for lease in self._lease_records.list_active_leases()
            if lease.session_id is not None and lease.harness_id is not None
        )

    def assemble(
        self,
        key: HarnessAssemblyKey,
        current: HarnessSet | None,
        active_ids: frozenset[str],
        *,
        recovering: bool = False,
    ) -> HarnessSet:
        """The set ``key`` names over the runner's ``current`` set, whose selection a rebuild may keep; ``recovering``
        assembles only the retained bindings' recovery set."""
        inputs = cast(HarnessAssemblyInputs, key.values[0])
        sections = HarnessSections(inputs.sections)
        settings = HarnessSettings(
            inputs.root,
            inputs.autonomy,
            inputs.config_dir,
            inputs.worker_env,
            inputs.transcripts_root,
            sections,
            inputs.runner_id,
        )
        tool_env = inputs.worker_env.tool()
        if tool_env != self._version_env:
            self._version_env = tool_env
            self._binary_versions = self._binary_versions.with_identities(ToolBinaryIdentity(tool_env))
        versions = CachedVersionProbe(VersionProbe(self._children, tool_env), self._binary_versions)
        held_selection = (
            current.selection if current is not None and key.preserve_selection and not recovering else None
        )
        chosen = (
            held_selection
            or (None if recovering else self._selection)
            or select_harness_bindings(sections, versions=versions)
        )
        recovery_sections: tuple[Any, ...] = ()
        pending_recovery: frozenset[str] = frozenset()
        if not recovering and self._ready:
            families = harness_families()
            recovery = select_recovery_bindings(families, tuple(sections), active_ids, versions)
            pending_recovery = recovery.pending
            if recovery.declaration_indexes:
                chosen = BindingSelection(
                    {
                        **chosen.chosen,
                        **{
                            harness_id: families[harness_id][index]
                            for harness_id, index in recovery.declaration_indexes.items()
                        },
                    }
                )
                recovery_sections = tuple(
                    replace(cast(Any, section), enabled=True)
                    if section.harness_id in recovery.declaration_indexes
                    else section
                    for section in sections
                )
            for binary in recovery.forget_binaries:
                self._binary_versions.forget(binary)
        if current is not None and key.retry_unresolved and frozenset(pending_recovery) == current.pending_recovery:
            return current
        snapshot = inputs.bundle
        if inputs.publish and inputs.config_dir is not None and snapshot is None:
            snapshot = publish_harness_bundle(
                inputs.config_dir,
                inputs.root,
                autonomy=inputs.autonomy,
                sections=sections,
                selection=chosen,
            )
        environment = dict(inputs.runner_environ)
        plan = combined_telemetry_plan(
            settings,
            selection=chosen,
            bundle=snapshot,
            harness_telemetry_enabled=inputs.telemetry_enabled,
            runner_environ=environment,
        )
        corpus = CommittedCorpus()
        harnesses, probes = build_production_harnesses(
            settings,
            selection=chosen,
            executor=self._executor,
            process=self._process,
            children=self._children,
            clock=self._clock,
            monotonic_clock=self._monotonic_clock,
            spawn_roots=inputs.spawn_roots,
            corpus=corpus,
            bundle=snapshot,
            harness_telemetry_enabled=inputs.telemetry_enabled,
            runner_environ=environment,
            versions=versions,
        )
        default_id = default_harness_id(harnesses)
        if default_id is not None:
            harnesses.transcript_source(default_id)
        health = HarnessHealthCache(
            clock=self._clock,
            probes=probes,
            corpus=corpus,
            selftest_results=self._selftest_results,
            configured_tiers=configured_tiers(sections),
        )
        capability_versions = HarnessVersionCache(
            clock=self._clock,
            binary_versions=self._binary_versions,
            binaries={section.harness_id: section.binary for section in sections if section.enabled},
            service_harnesses=frozenset(
                section.harness_id
                for section in sections
                if section.enabled and chosen.of(section.harness_id).service_version
            ),
        )
        selected_set = HarnessSet(
            chosen,
            snapshot,
            harnesses,
            probes,
            health,
            plan,
            capability_versions,
            recovery_only=recovering,
            pending_recovery=frozenset(pending_recovery),
        )
        if recovery_sections:
            recovery_key = replace(
                key, values=(replace(inputs, sections=recovery_sections, publish=False, bundle=snapshot),)
            )
            selected_set = replace(
                selected_set, recovery=self.assemble(recovery_key, current, active_ids, recovering=True)
            )
        return selected_set


def runner_harness_assembly(
    built: BuiltRunner,
    compose: RunnerCompose,
    tracing: TracingSettings,
    readiness: ReadinessService,
    workspaces: HostWorkspaces,
    children: IChildProcesses,
    process: LinuxProcessProbe,
    clock: IClock,
    monotonic_clock: IMonotonicClock,
    platform_tracing: IPlatformTracing,
    executor: SpawnerExecutor,
    lease_records: IReadChunkLeaseRepository,
    selftest_results: IWriteSelfTestResultRepository,
) -> RunnerHarnessAssembly:
    return RunnerHarnessAssembly(
        built,
        compose,
        tracing=tracing,
        ready=readiness.evaluate().ready,
        workspaces=workspaces,
        children=children,
        process=process,
        clock=clock,
        monotonic_clock=monotonic_clock,
        platform_tracing=platform_tracing,
        executor=executor,
        lease_records=lease_records,
        selftest_results=selftest_results,
    )


def open_runner_harness_sets(assembly: RunnerHarnessAssembly) -> Iterator[HarnessSets]:
    """A runner's harness sets, opened on their first set so a bad entry fails the child's opening; closing forgets
    the invocations each set retains."""
    sets = HarnessSets(assembly.assemble)
    sets.select(assembly.first_key(), assembly.active_harness_ids)
    try:
        yield sets
    finally:
        sets.clear()


@dataclass(frozen=True)
class RunnerHarnessKey:
    """The harness assembly key a runner's rebuild selects from its current configuration."""

    assembly: RunnerHarnessAssembly

    def __call__(self, current: RunnerConfig) -> HarnessAssemblyKey:
        return self.assembly.key_for(current)


def runner_harness_key(assembly: RunnerHarnessAssembly) -> RunnerHarnessKey:
    return RunnerHarnessKey(assembly)


def runner_settings_reader(
    built: BuiltRunner,
    host_config: HostConfig,
    compose: RunnerCompose,
    settings: IWriteRunnerSettings,
    host_settings: HostSettingsReader,
) -> RunnerSettingsReader | None:
    """A runner's settings reader over the entry it projected from, layered on the host's reader; ``None`` when its
    compose options read no settings or it projected from no entry."""
    if not compose.settings or built.entry is None:
        return None
    return RunnerSettingsReader(host_config, built.entry, settings, host_settings=host_settings)


def runner_settings_seed(
    reader: RunnerSettingsReader | None, settings: IWriteRunnerSettings, transactions: IRunnerTransactions
) -> ISeedRunnerSettings | None:
    """The seed of a runner's settings record over its reader's entry; ``None`` unless that entry is authored."""
    if reader is None or reader.entry.authored is None:
        return None
    return reader.seeder(settings, transactions)


def runner_process(
    built: BuiltRunner,
    identity: RunnerIdentityHolder,
    identity_verdict: IdentityVerdictHolder,
) -> RunnerProcess:
    """A runner child's roster entry over the holders its child registers."""
    return RunnerProcess(runner_id=built.id, identity=identity, identity_verdict=identity_verdict)


class RunnerServices[T]:
    """Each of the host's runners' ``key``, resolved from its child at each read: ``None`` for a runner it holds no
    child of, or whose child is closing."""

    def __init__(self, runners: HostRunnerSet[Any, Any, Any], key: type[T]) -> None:
        self._runners = runners
        self._key = key

    def of(self, runner_id: str) -> T | None:
        child = self._runners.child_of(runner_id)
        if child is None:
            return None
        try:
            return child.resolver.get(self._key)
        except ScopeClosed as closed:
            if closed.lifetime is not Lifetime.RUNNER:
                raise
            return None


def runner_retirements(runners: HostRunnerSet[Any, Any, Any]) -> IRunnerRetirements:
    return RunnerServices[IWatchRetiredRunner](runners, RetiredRunnerWatch)


def runner_attempt_records(runners: HostRunnerSet[Any, Any, Any]) -> IRunnerAttemptRecords:
    return RunnerServices(runners, IWriteExternalUsageAttemptRepository)


def runner_event_publishers(runners: HostRunnerSet[Any, Any, Any]) -> IRunnerEventPublishers:
    return RunnerServices(runners, cast("type[IRunnerEventPublisher]", IRunnerEventPublisher | None))


@dataclass(frozen=True)
class RunnerApplyTarget:
    """One runner's settings record as a host settings document reaches it: its reader and its record."""

    reader: RunnerSettingsReader
    record: IWriteRunnerSettings


def runner_apply_target(reader: RunnerSettingsReader | None, record: IWriteRunnerSettings) -> RunnerApplyTarget | None:
    """``None`` for a runner with no settings reader, which no document reaches."""
    return RunnerApplyTarget(reader, record) if reader is not None else None


class ServedApplyTargets:
    """The settings record of each runner the app serves when a host settings document is applied, read from one
    :meth:`HostRunnerRegistry.current`; a runner with no settings reader, or whose child is closing, is left out."""

    def __init__(self, registry: HostRunnerRegistry) -> None:
        self._registry = registry

    def current(self) -> dict[str, RunnerApplyTarget]:
        # The optional role is a type form, which ``_each_served``'s ``type[T]`` does not admit.
        role = cast("type[RunnerApplyTarget | None]", RunnerApplyTarget | None)
        return {
            served.runner_id: target
            for served, target in _each_served(self._registry.current(), role)
            if target is not None
        }

    def records(self) -> dict[str, IWriteRunnerSettings]:
        return {runner_id: target.record for runner_id, target in self.current().items()}

    def entries(self) -> dict[str, RunnerEntry]:
        return {runner_id: target.reader.entry for runner_id, target in self.current().items()}


_held_settings_records_conforms: type[IHeldSettingsRecords] = ServedApplyTargets


def served_apply_targets(registry: HostRunnerRegistry) -> ServedApplyTargets:
    return ServedApplyTargets(registry)


def build_host_settings_application(
    host: IWriteHostSettings,
    workspaces: IWriteHostWorkspaceRecords,
    subscriptions: IWriteHostSubscriptionRecords,
    targets: ServedApplyTargets,
    transactions: IHostTransactions,
    reads: IRunnerReadUnits,
    reader: HostSettingsReader,
    clock: IClock,
    images: MarkImages,
    drivers: IWakeDrivers,
) -> HostSettingsApplication:
    """The host settings document's apply and export over the host's records and each served runner's, judged through
    ``reader`` and each served runner's file entry."""
    return HostSettingsApplication(
        HostSettingsRecords(host, workspaces, subscriptions, targets),
        transactions,
        reads,
        HostApplyJudge(reader, targets.entries),
        HOST_REGISTRY,
        clock,
        images,
        drivers=drivers,
    )


def running_host_runner_service(
    host_config: HostConfig,
    hosted: IWriteHostedRunnerRepository,
    names: IReadRunnerNames,
    admitted: IAdmittedRunners,
    hub_tokens: IWriteAdmittedHubToken,
    transactions: IHostTransactions,
    tokens: HubTokens,
    clock: IClock,
    in_force: HostSettingsInForce | None,
    images: MarkImages,
    hub: IHostRunnerHub,
) -> HostedRunnerService:
    """The service that adds and retires a running host's runners, under the host's token through ``hub``, over
    the host's own stores, admitted runners' repositories and sealed tokens. A host holding settings in force judges a
    new runner by its reader; any other by ``host_config``."""
    return hosted_runner_service(
        host_config,
        hosted=hosted,
        names=names,
        admitted=admitted,
        hub_tokens=hub_tokens,
        transactions=transactions,
        tokens=tokens.ready_to_seal,
        judged=in_force.reader.current if in_force is not None else lambda: host_config,
        images=images,
        hub=hub,
        clock=clock,
    )


class FirstServedIdentity:
    """The identity of the first runner the app serves now."""

    def __init__(self, registry: HostRunnerRegistry) -> None:
        self._registry = registry

    def current(self) -> RunnerIdentity | None:
        for served in self._registry.served:
            if served.identity is not None:
                return served.identity.current()
        return None


class RegistryServedRunners:
    """The runners the app serves now, each read from one :meth:`HostRunnerRegistry.current`; a runner whose child
    refuses as closing is left out."""

    def __init__(self, registry: HostRunnerRegistry) -> None:
        self._registry = registry

    def views(self) -> ServedRunnerViews:
        current = self._registry.current()
        served = tuple(
            (ServedRunnerName(each.runner_id, live_runner_name(each.identity, each.name)), view)
            for each, view in _each_served(current, ServedRunnerView)
        )
        return ServedRunnerViews(served, current.halted)


def _each_served[T](registry: RunnerRegistry, service: type[T]) -> Iterator[tuple[ServedRunner, T]]:
    """Each runner ``registry`` serves beside its ``service``, leaving out a runner whose child is closing."""
    for served in registry.served:
        if served.child is None:
            continue
        try:
            resolved = served.child.resolver.get(service)
        except ScopeClosed as closed:
            if closed.lifetime is not Lifetime.RUNNER:
                raise
            continue
        yield served, resolved


_served_runners_conforms: type[ServedRunners] = RegistryServedRunners


def served_runners(registry: HostRunnerRegistry) -> ServedRunners:
    return RegistryServedRunners(registry)


def open_app_hub_client(config: RunnerConfig, tracing: IPlatformTracing) -> Iterator[AppHubClient]:
    """The host's real, network-reaching hub client, instrumented, closed with the host scope."""
    client = _instrumented(httpx2.Client(base_url=config.hub_url, timeout=5.0), tracing, "hub client")
    try:
        yield AppHubClient(client)
    finally:
        client.close()


def system_hub_retry_clock() -> HubRetryClock:
    return HubRetryClock(SystemMonotonicClock())


def served_runner_registry(roster: HostRunnerRoster) -> HostRunnerRegistry:
    """The app's live runner registry, holding the host's halted runners until each served one is placed."""
    return HostRunnerRegistry(RunnerRegistry((), roster.halted))


def borrowed_runner_registry(borrowed: BorrowedRunners) -> HostRunnerRegistry:
    return borrowed.runners


def host_sign_in(
    registration: ICurrentHostRegistration, host_identity: ICurrentHostIdentity, runners: HostRunnerRegistry
) -> ISignInClient | None:
    """A registered host signs in as itself; an unregistered one as its first served runner."""
    if registration.current().registered():
        return HostSignInClient(registration, host_identity)
    return RunnerSignInClient(FirstServedIdentity(runners))


def host_free_sign_in(
    registration: ICurrentHostRegistration,
    host_identity: ICurrentHostIdentity,
    identity: ICurrentRunnerIdentity | None,
) -> ISignInClient | None:
    """:func:`host_sign_in` on an app built without a host root: a registered host signs in as itself, else the app's
    runner identity, if any."""
    if registration.current().registered():
        return HostSignInClient(registration, host_identity)
    if identity is not None:
        return RunnerSignInClient(identity)
    return None


def federation_settings(config: RunnerConfig, sign_in: ISignInClient | None) -> FederationSettings | None:
    if sign_in is None:
        return None
    return FederationSettings(
        public_origins=config.public_origins,
        hub_url=config.hub_url,
        client=sign_in,
        role_policy=config.role_policy,
    )


def app_hub_auth_mode(client: AppHubClient, clock: HubRetryClock) -> IHubAuthMode:
    return HttpHubAuthMode(client.client, clock.clock, disabled_type=IDP_DISABLED)


class ServedSignInCredential:
    """What the host asks its hub about its signed-in people with: its host token while it holds one, else the held
    token of the first runner it serves now — none before it serves one."""

    def __init__(self, host_token: str, registry: HostRunnerRegistry) -> None:
        self._host_token = host_token
        self._registry = registry

    def auth_headers(self) -> dict[str, str]:
        if self._host_token:
            return {"Authorization": f"Bearer {self._host_token}"}
        for served in self._registry.current().served:
            if served.child is None:
                continue
            try:
                token = served.child.resolver.get(ICurrentHubToken | None)
            except ScopeClosed as closed:
                if closed.lifetime is not Lifetime.RUNNER:
                    raise
                continue
            if token is not None:
                return token.auth_headers()
        return {}


_served_sign_in_credential_conforms: type[ISignInCredential] = ServedSignInCredential


def host_sign_in_credential(options: HostHubOptions, runners: HostRunnerRegistry) -> ISignInCredential:
    return ServedSignInCredential(options.token, runners)


def host_free_sign_in_credential(runners: HostRunnerRegistry) -> ISignInCredential:
    """:func:`host_sign_in_credential` on an app built without a host root, which holds no host token."""
    return ServedSignInCredential("", runners)


@dataclass(frozen=True)
class ReportedHubAnswers:
    """:class:`IHubAnswers` from the host's own reports: when the hub last answered one."""

    registration: ICurrentHostRegistration

    def answered_at(self) -> datetime | None:
        return self.registration.current().answered_at


def host_hub_answers(registration: ICurrentHostRegistration) -> IHubAnswers:
    return ReportedHubAnswers(registration)


def host_free_hub_answers() -> IHubAnswers:
    """:func:`host_hub_answers` on an app built without a host root, which makes no reports."""
    return NoHubAnswers()


def app_sign_in_confirmer(client: AppHubClient, credential: ISignInCredential) -> ISignInConfirmer:
    return HttpSignInConfirmer(client.client, credential, ended_type=SIGN_IN_ENDED)


def app_jwks_cache(client: AppHubClient) -> IJwksCache:
    return JwksCache(client.client, "/api/auth/jwks.json")


def app_trusted_proxies(config: RunnerConfig) -> TrustedProxies:
    """The reverse-proxy trust set, empty by default — so ``X-Forwarded-Proto`` is ignored from every peer."""
    return TrustedProxies.parse(config.trusted_proxies)


def app_hub_origin(config: RunnerConfig) -> HubOrigin:
    """The one cross-origin caller ``GET /api/health`` admits."""
    return HubOrigin.of(config.hub_url)


def app_session_length(config: RunnerConfig) -> SessionLength:
    """The sign-in length the app boots with; a host holds its live ``auth.session_seconds`` over it."""
    seconds = config.auth_session_seconds
    return SessionLength(lambda: seconds)


def app_session_secret(config: RunnerConfig) -> SessionSecret:
    """The configured secret keeps sessions alive across a restart; without one, a fresh per-process secret means a
    restart invalidates every live session."""
    if config.session_secret:
        return SessionSecret(config.session_secret)
    get_logger("winter_fleet.runner").warning(
        "session secret unset; sessions will not survive a runner restart", env_var=config.session_secret_env
    )
    return SessionSecret(secrets.token_bytes(32))


def served_runner_config(built: BuiltRunner) -> RunnerConfig:
    """``built``'s configuration under the id its stores are bound to."""
    return replace(built.config, runner_id=built.id)


def runner_own_config(built: BuiltRunner) -> ServedRunnerConfig:
    return ServedRunnerConfig(served_runner_config(built))


def proxy_identity_check(built: BuiltRunner, verdict: IdentityVerdictHolder, clock: IClock) -> IIdentityOnContact:
    """The identity check a runner's hub forward runs: a first contact with the hub, it asks which runner its token
    names."""
    return ProxyIdentityCheck(built.id, verdict, clock)


def proxy_token_identity(client: HubProxyClient) -> ITokenIdentityReader:
    return HttpHubClient(client.client)


def served_hub_proxy_client(client: HubProxyClient) -> HubProxyClient | None:
    return client


def host_free_runner_config(built: BuiltRunner) -> ServedRunnerConfig:
    """A host-free runner child's config, as the app was handed it."""
    return ServedRunnerConfig(built.config)


def host_free_runner_events(built: BuiltRunner, events: EventBroker | None) -> IRunnerEventPublisher | None:
    """A host-free runner child's event publisher over the app's broker; ``None`` without one."""
    return RunnerEventPublisher.over(events, built.id)


def host_free_selftests(
    children: IChildProcesses,
    process: LinuxProcessProbe,
    clock: IClock,
    monotonic_clock: IMonotonicClock,
    tool_profile: ToolProfileHolder,
    results: IWriteSelfTestResultRepository,
) -> SelfTestService:
    """The adapter-drift canary of a host-free runner child, recording its results in the child's store."""
    return selftest_service(children, process, clock, monotonic_clock, tool_profile, results)


def host_free_tool_profile(built: BuiltRunner, tracing: TracingSettings) -> ToolProfileHolder:
    """The environment a host-free runner child's tools launch under, over its own config and the app's tracing."""
    return ToolProfileHolder(built.config.tool_env(tracing))


def served_runner_view(
    config: ServedRunnerConfig,
    verdict: ICurrentIdentityVerdict | None,
    status: RunnerStatusService | None,
    environments: IReadEnvironmentRepository,
) -> ServedRunnerView:
    return ServedRunnerView(config.config, verdict, status, environments)


#: What answers a resolution of the controlled clock on a host running any other.
CONTROLLED_CLOCK_ABSENT = "controlled clock"


def app_controlled_clock(clock: IClock) -> ControlledClock:
    """The app's clock, narrowed to the controllable one; absent on a host running any other."""
    if not isinstance(clock, ControlledClock):
        raise ServiceAbsent(CONTROLLED_CLOCK_ABSENT)
    return clock


def served_workspaces_of(registry: IWorkspaceEntries) -> tuple[ServedWorkspace, ...]:
    """The host's active workspaces as its registry holds them now, each over its provider's pool."""
    return tuple(
        ServedWorkspace(
            workspace_id=entry.workspace_id,
            env_pool=entry.provider.pool(),
            max_environments=entry.max_environments,
        )
        for entry in registry.entries()
    )


def host_served_workspaces(workspaces: HostWorkspaces) -> HostServedWorkspaces:
    """The workspaces the host's registry in force serves, read at each call."""
    return HostServedWorkspaces(functools.partial(served_workspaces_of, workspaces))


def host_declared_subscriptions(tick_in_force: HostTickInForce[SubscriptionDeclaration]) -> HostDeclaredSubscriptions:
    """The subscriptions the host tick holds in force, read at each call."""
    return HostDeclaredSubscriptions(tick_in_force.subscriptions)


def hub_proxies(
    config: ServedRunnerConfig | None,
    client: HubProxyClient | None,
    clock: HubRetryClock,
    token: ICurrentHubToken | None,
    identity: IIdentityOnContact | None,
    token_identity: ITokenIdentityReader | None,
) -> HubProxies:
    """A runner's forward channels to the hub; a lacked hub or proxy client refuses when a route names its channel,
    not here."""
    return HubProxies(
        config.config if config is not None else None,
        client.client if client is not None else None,
        clock.clock,
        token,
        identity,
        token_identity,
    )


def _runner_hub_client(built: BuiltRunner, token: HubTokenHolder, tracing: IPlatformTracing) -> httpx2.Client:
    client = httpx2.Client(base_url=built.config.hub_url, timeout=15.0, auth=HeldTokenAuth(token))
    return _instrumented(client, tracing, "runner's hub client")


def open_archived_transcript_client(
    built: BuiltRunner, token: HubTokenHolder, tracing: IPlatformTracing
) -> Iterator[ArchivedTranscriptClient]:
    """The runner's authenticated archived-transcript client, closed with its child."""
    client = _runner_hub_client(built, token, tracing)
    try:
        yield ArchivedTranscriptClient(client)
    finally:
        client.close()


def open_hub_proxy_client(
    built: BuiltRunner, token: HubTokenHolder, tracing: IPlatformTracing
) -> Iterator[HubProxyClient]:
    """The runner's authenticated route-forward client, its own lifetime and timeout beside the archived one's,
    closed with its child."""
    client = _runner_hub_client(built, token, tracing)
    try:
        yield HubProxyClient(client)
    finally:
        client.close()


def hermetic_hub_proxy_client() -> httpx2.Client:
    """A hub proxy client that never reaches the network: every forward answers ``404``."""
    return httpx2.Client(
        transport=httpx2.MockTransport(lambda _request: httpx2.Response(404)),
        base_url="http://runner-hub-proxy-client-hermetic-default.invalid",
    )


def floor_clear_service(
    usage_limits: IWriteRunnerUsageLimitRepository, config: RunnerConfig, clock: IClock
) -> RunnerFloorClearService:
    """The runner's floor clears, over the first subscription it names."""
    subscriptions = config.resolved_subscriptions()
    return RunnerFloorClearService(usage_limits, subscriptions[0].slug if subscriptions else None, clock)


def runner_floor_clears(
    usage_limits: IWriteRunnerUsageLimitRepository, built: BuiltRunner, clock: IClock
) -> RunnerFloorClearService:
    return floor_clear_service(usage_limits, built.config, clock)


def selftest_service(
    children: IChildProcesses,
    process: LinuxProcessProbe,
    clock: IClock,
    monotonic_clock: IMonotonicClock,
    tool_profile: IToolProfile,
    results: IWriteSelfTestResultRepository,
) -> SelfTestService:
    """The adapter-drift canary, its scratch ``git`` launched under ``tool_profile``, recording its results in
    ``results``."""
    return SelfTestService(
        scratch_git=SubprocessScratchGit(children, tool_profile),
        process=process,
        elicitation_replies=ElicitationFiles(root=""),
        clock=clock,
        monotonic_clock=monotonic_clock,
        results=results,
    )


def runner_selftests(
    children: IChildProcesses,
    process: LinuxProcessProbe,
    clock: IClock,
    monotonic_clock: IMonotonicClock,
    tool_profile: ToolProfileHolder,
    results: IWriteSelfTestResultRepository,
) -> SelfTestService:
    return selftest_service(children, process, clock, monotonic_clock, tool_profile, results)


def harnesses_for_lease(harness_sets: HarnessSets, lease_id: str) -> HarnessRegistry:
    """The running worker's assembly, falling back to the current assembly after release or restart."""
    return harness_sets.owner(lease_id).registry


def runner_lease_service(
    clock: IClock,
    process: LinuxProcessProbe,
    lease_record: IReadChunkLeaseRepository,
    liveness: IReadLeaseLivenessRepository,
    asks: IReadAskRepository,
    environments: IReadEnvironmentRepository,
    overload: IReadOverloadRepository,
    elicitations: IReadElicitationRepository,
    git_commits: IReadGitCommitDeclarationRepository,
    takeovers: IReadTakeoverRepository,
    escalations: IReadEscalationRepository,
    reads: IRunnerReadUnits,
    host_settings: HostSettingsReader,
) -> LocalLeaseService:
    """The runner's lease reads."""
    return LocalLeaseService(
        clock,
        process,
        lease_record=lease_record,
        liveness=liveness,
        asks=asks,
        environments=environments,
        overload=overload,
        elicitations=elicitations,
        git_commits=git_commits,
        takeovers=takeovers,
        escalations=escalations,
        reads=reads,
        stale_after=host_settings.live(lambda config: config.workers.hung_after),
    )


def runner_transcripts(
    lease_record: IReadChunkLeaseRepository,
    liveness: IReadLeaseLivenessRepository,
    transcript_ledger: IReadTranscriptLedgerRepository,
    environments: IReadEnvironmentRepository,
    harness_sets: HarnessSets,
    workspaces: HostWorkspaces,
    archived: ArchivedTranscriptClient,
) -> TranscriptService:
    """The runner's transcripts, each lease's read through the harness set it ran under."""

    def transcripts_for_lease(lease_id: str) -> HarnessTranscriptRepositories:
        stamp = liveness.latest_spawn_settings([lease_id]).get(lease_id)
        return HarnessTranscriptRepositories(
            harnesses_for_lease(harness_sets, lease_id), stamp.transcripts_root if stamp else None
        )

    def transcripts_for_invocation(lease_id: str, generation: int) -> HarnessTranscriptRepositories:
        stamp = liveness.spawn_settings(lease_id, generation)
        registry = harness_sets.owner(lease_id, generation).registry
        return HarnessTranscriptRepositories(registry, stamp.transcripts_root if stamp else None)

    return TranscriptService(
        leases=lease_record,
        transcript_ledger=transcript_ledger,
        environments=environments,
        transcripts=HarnessTranscriptRepositories(harness_sets.current.registry),
        transcripts_for_lease=transcripts_for_lease,
        transcripts_for_invocation=transcripts_for_invocation,
        archived=HttpArchivedTranscriptRepository(archived.client),
        workspaces=workspaces,
    )


def runner_takeover(
    clock: IClock,
    process: LinuxProcessProbe,
    takeover: IWriteTakeoverRepository,
    lease_record: IReadChunkLeaseRepository,
    asks: IReadAskRepository,
    outbound: IReadOutboundRepository,
    tokens: IWriteTokenRepository,
    transactions: IRunnerTransactions,
    runner: IRunnerLockOwner,
    elicitations: IWriteElicitationRepository,
    built: BuiltRunner,
    harness_sets: HarnessSets,
    workspaces: HostWorkspaces,
    events: IRunnerEventPublisher | None,
) -> TakeoverService:
    return TakeoverService(
        clock,
        process,
        takeover=takeover,
        held=TakeoverHeldReads(leases=lease_record, asks=asks, outbound=outbound, tokens=tokens),
        transactions=transactions,
        runner_id=runner.runner_id,
        elicitations=elicitations,
        local_api_url=built.config.local_api_url,
        harnesses_for_lease=functools.partial(harnesses_for_lease, harness_sets),
        workspaces=workspaces,
        events=events,
    )


def runner_requeue(
    requeue: IWriteRequeueRepository,
    outbound: IWriteOutboundRepository,
    holds: IReadChunkHolds,
    transactions: IRunnerTransactions,
    runner: IRunnerLockOwner,
    clock: IClock,
) -> RequeueService:
    return RequeueService(requeue, outbound, holds, transactions, runner.runner_id, clock)


def runner_attachments(
    attachments: IWriteAttachmentRepository,
    outbound: IWriteOutboundRepository,
    transactions: IRunnerTransactions,
    clock: IClock,
    proxy: HubProxyClient,
    verdict: IdentityVerdictHolder,
) -> AttachmentService:
    return AttachmentService(
        attachments,
        clock,
        outbound,
        transactions,
        stage_check=VerifiedHubClient(HttpHubClient(proxy.client), verdict),
    )


def runner_git_commit_declarations(
    declarations: IWriteGitCommitDeclarationRepository,
    outbound: IWriteOutboundRepository,
    transactions: IRunnerTransactions,
    clock: IClock,
    workspaces: HostWorkspaces,
) -> GitCommitDeclarationService:
    """Takes the workspaces too: a declaration is checked against the environment's repo manifest."""
    return GitCommitDeclarationService(
        declarations,
        clock,
        workspaces,
        outbound=outbound,
        transactions=transactions,
    )


def runner_trace_status(
    settings: TracingSettings,
    lease_traces: IReadLeaseTraces,
    clock: IClock,
    receiver: TelemetryReceiver,
    built: BuiltRunner,
    harness_sets: HarnessSets,
) -> LeaseTraceStatusReader:
    return LeaseTraceStatusReader(
        settings=settings,
        leases=lease_traces,
        clock=clock,
        receiver=receiver.span_counter,
        replay_max_window=built.config.tracing.replay_max_window,
        harness_telemetry=harness_sets.current.telemetry,
        harness_span_receiver=receiver.harness_span_counter,
        metric_receiver=receiver.metric_bounds.counter,
        log_receiver=receiver.log_bounds.counter,
    )


def runner_settings_authoring(
    reader: RunnerSettingsReader | None,
    settings: IWriteRunnerSettings,
    transactions: IRunnerTransactions,
    images: MarkImages,
) -> RunnerSettingsAuthoring | None:
    """The runner's settings writes, over its settings reader; none without one."""
    if reader is None:
        return None
    assert reader.entry.id is not None
    return RunnerSettingsAuthoring(reader, settings, HOST_REGISTRY, transactions, reader.entry.id, images)


def runner_reconcile(
    roster: IReadHostedRunnerRepository,
    tokens: IWriteHubTokenRepository,
    tick_in_force: HostTickInForce[SubscriptionDeclaration],
    runners: HostRunnerSet[Any, Any, Any],
    source: IHostedRunnerSource[BuiltRunner],
    failures: RunnerStartFailures,
) -> HostRunnerReconcile[Any, Any, Any]:
    def report() -> None:
        # The tick in force is read at each report: the host holds its own only after this reconcile may be built.
        tick_in_force.current().report()

    return HostRunnerReconcile(roster, tokens, report, runners, source, failures)


def registered_host_pass_stepper(
    tick_in_force: HostTickInForce[SubscriptionDeclaration],
    clock: IClock,
    settings: HostSettingsInForce | None,
    records: HostRecordsReconcile | None,
    retirements: RetirementNotices,
    reconcile: HostRunnerReconcile[Any, Any, Any] | None,
) -> HostPassStepper:
    return host_pass_stepper(
        tick_in_force,
        clock=clock,
        settings=settings,
        records=records,
        retirements=retirements,
        reconcile=reconcile.run if reconcile is not None else None,
    )


def runner_store_binding(built: BuiltRunner) -> RunnerStoreBinding:
    """The runner a child's stores are bound to: its hosted row's id, never the host file's."""
    return RunnerStoreBinding(built.id)
