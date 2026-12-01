"""The runner host, runner process and store composition root.

It names only the ``runner/store/internal/`` adapters the host settings document is built over; runner stores come from
the store wiring, and every other collaborator takes a Protocol seam or the
:class:`~blizzard.runner.stores.RunnerStores` bundle."""

from __future__ import annotations

import contextlib
import functools
import os
import secrets
import socket
import threading
import weakref
from collections.abc import Callable, Generator, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import tzinfo
from pathlib import Path
from typing import Any, Protocol, cast

import httpx2
from sqlalchemy import Engine

from blizzard import __version__
from blizzard.foundation.clock import (
    ControlledClock,
    IClock,
    IMonotonicClock,
    SystemClock,
    SystemMonotonicClock,
    resolve_clock,
)
from blizzard.foundation.flags import FlagRegistry, Flags, resolve_flags
from blizzard.foundation.forwarded import TrustedProxies
from blizzard.foundation.host_record_kind import RecordKind
from blizzard.foundation.logging import get_logger
from blizzard.foundation.platform_tracing.handle import (
    DisabledPlatformTracing,
    IPlatformTracing,
    build_platform_tracing,
)
from blizzard.foundation.registry.interface import Lifetime, ScopeClosed, ServiceAbsent, port
from blizzard.foundation.registry.legacy import LegacyRegistry
from blizzard.foundation.registry.scopes import OwnedChild, ScopeValues, open_child, supply
from blizzard.foundation.roles import collaborator, domain_model
from blizzard.foundation.runner_start_step import RunnerStartStep
from blizzard.foundation.secrets.factories import secret_cipher
from blizzard.foundation.secrets.sealing import ISecretCipher, SealedValue
from blizzard.foundation.settings_record.vocabulary import Entry
from blizzard.foundation.store.engine import create_engine_from_url
from blizzard.foundation.store.migrations import MigrationRunner
from blizzard.foundation.store.readiness import Readiness, ReadinessService
from blizzard.foundation.trace_export.exporter import ITraceExporter
from blizzard.foundation.trace_export.settings import TracingSettings
from blizzard.runner.api.app_roles import (
    AppHubClient,
    ArchivedTranscriptClient,
    BorrowedRunner,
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
from blizzard.runner.api.federation import (
    FederationSettings,
    HostSignInClient,
    ISignInClient,
    RunnerSignInClient,
)
from blizzard.runner.api.hub_proxy import HubProxies
from blizzard.runner.api.wiring import (
    RUNNER_STORE,
    HostRunnerRegistry,
    RunnerRegistry,
    ServedRunner,
    ServedRunners,
    ServedWorkspace,
)
from blizzard.runner.auth.hub_auth_mode import IHubAuthMode
from blizzard.runner.auth.internal.http_hub_auth_mode import HttpHubAuthMode
from blizzard.runner.auth.internal.http_jwks_cache import JwksCache
from blizzard.runner.auth.jwks_cache import IJwksCache
from blizzard.runner.auth.tokens import IReadTokenRepository
from blizzard.runner.config import (
    HostWorkspace,
    ProjectBinding,
    RunnerConfig,
    SubscriptionDeclaration,
    worker_shell_refusal,
)
from blizzard.runner.config_keys import HOST_REGISTRY
from blizzard.runner.config_table import ConfigError
from blizzard.runner.environments.repository import IReadEnvironmentRepository
from blizzard.runner.environments.workspaces import (
    HostWorkspaces,
    IWorkspaceEntries,
    IWorkspaceSpawnRoots,
)
from blizzard.runner.events.broker import EventBroker, RunnerEventPublisher
from blizzard.runner.events.publisher import IRunnerEventPublisher
from blizzard.runner.harness.binding_selection import BindingSelection, CachedVersionProbe, probed_binary
from blizzard.runner.harness.bundle import BundleSnapshot
from blizzard.runner.harness.capability_snapshot import BinaryVersionCache, HarnessVersionCache, default_harness_id
from blizzard.runner.harness.declaration import IVersionSelectedDeclaration
from blizzard.runner.harness.harness_set import HarnessAssemblyInputs, HarnessAssemblyKey, HarnessSet, HarnessSets
from blizzard.runner.harness.harness_telemetry_plan import HarnessTelemetryNames, HarnessTelemetryPlan
from blizzard.runner.harness.health_cache import HarnessHealthCache, IReadHarnessHealth
from blizzard.runner.harness.internal.binary_identity import ToolBinaryIdentity
from blizzard.runner.harness.internal.bundle_publisher import bundle_source_identity
from blizzard.runner.harness.internal.committed_corpus import CommittedCorpus
from blizzard.runner.harness.internal.version_probe import VersionProbe
from blizzard.runner.harness.registry import HarnessRegistry, IHarnessKnownRegistry, IHarnessSelfTestRegistry
from blizzard.runner.harness.wiring import (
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
from blizzard.runner.host_config import (
    GRADUATION_PROCEDURE,
    RUNNER_PATH_KEYS,
    UNSUFFIXED_TOKEN_VARIABLE,
    BuiltRunner,
    HaltedRunner,
    HostConfig,
    RunnerEntry,
    read_legacy_document,
)
from blizzard.runner.host_file import (
    HostFileEditor,
    bindings_literal,
    runner_table,
    runner_value,
    string_literal,
    with_runner_values,
)
from blizzard.runner.host_keys import (
    ENV_HOST_SECRET_KEY,
    host_key_provider,
    host_token_keys,
    sealing_key_provider,
)
from blizzard.runner.host_layout import (
    HOST_CONFIG_FILENAME,
    HostLayout,
    hold_host,
)
from blizzard.runner.host_records.model import HostRecord, HostRecordsSnapshot, key_name
from blizzard.runner.host_records.ports import IReadHostSubscriptionRecords, IReadHostWorkspaceRecords
from blizzard.runner.host_records.prompt import PromptChange
from blizzard.runner.host_records_live import (
    HostRecordsReconcile,
    build_host_record_services,
    credential_renewal_pass,
    external_usage_sample_pass,
)
from blizzard.runner.host_seeding import (
    HostedRunnerSeeder,
    IHostedRunnerSource,
    RunnerSettingsStoreFactory,
)
from blizzard.runner.host_settings_reader import (
    HostSettingsInForce,
    HostSettingsReader,
    HostSettingsSnapshot,
)
from blizzard.runner.hosting.names import RecordedName, hosted_name
from blizzard.runner.hosting.ports import IHostRunnerHub, IReadHostedRunnerRepository, IRunnerAdmission
from blizzard.runner.hosting.reconcile import RunnerStartFailure, RunnerStartFailures, reconcile
from blizzard.runner.hosting.retirement import RetirementNotices
from blizzard.runner.hosting.roster import HostRoster, beside_the_file_of
from blizzard.runner.hosting.service import HostedRunnerService
from blizzard.runner.hub.client import IHostHubClient, ITokenIdentityReader
from blizzard.runner.hub.flags import FlagsHolder
from blizzard.runner.hub.held_token import HubTokenHolder, ICurrentHubToken, IHubTokenSource
from blizzard.runner.hub.host_identity import HostIdentity, HostIdentityHolder, ICurrentHostIdentity
from blizzard.runner.hub.host_registration import (
    HostRegistration,
    HostRegistrationHolder,
    ICurrentHostRegistration,
)
from blizzard.runner.hub.hub_version import HubVersionHolder
from blizzard.runner.hub.identity import (
    HubRunnerBinding,
    ICurrentIdentityVerdict,
    ICurrentRunnerIdentity,
    IdentityVerdictHolder,
    IIdentityOnContact,
    IRunnerIdentityStore,
    RunnerIdentity,
    RunnerIdentityHolder,
)
from blizzard.runner.hub.identity_service import RetiredRunnerWatch
from blizzard.runner.hub.internal.http_hub import (
    HeldTokenAuth,
    HttpHostHubClient,
    HttpHubClient,
    RunnerIdentityTransport,
)
from blizzard.runner.hub.internal.token_file import HubTokenFile
from blizzard.runner.hub.outbound_buffer import IReadOutboundRepository
from blizzard.runner.hub.sealed_tokens import (
    HubTokens,
    IWriteHubTokenRepository,
    RunnerHubTokenSource,
    SealedHubToken,
    StoredToken,
    StoredTokenState,
)
from blizzard.runner.hub.served_projects import ServedProjectsAnswer
from blizzard.runner.hub.verified import VerifiedHubClient
from blizzard.runner.leases.activity import LocalLeaseService
from blizzard.runner.leases.asks import AskService, IReadAskRepository
from blizzard.runner.leases.escalations import IReadEscalationRepository
from blizzard.runner.leases.liveness import LeaseLivenessService
from blizzard.runner.leases.operator_requests import IReadAttachmentRepository, IReadRequeueRepository
from blizzard.runner.leases.record import IReadChunkLeaseRepository
from blizzard.runner.leases.session import LeaseSessionService
from blizzard.runner.lifecycle.artifacts import IReadGraphArtifactRepository
from blizzard.runner.lifecycle.identity_check import ProxyIdentityCheck
from blizzard.runner.lifecycle.judgement.git_commit_declaration import GitCommitDeclarationService
from blizzard.runner.lifecycle.judgement.internal.elicitation_files import ElicitationFiles
from blizzard.runner.lifecycle.registration import ISeedRunnerSettings
from blizzard.runner.lifecycle.takeover import IReadTakeoverRepository, TakeoverService
from blizzard.runner.listeners import Listeners
from blizzard.runner.loop.host_tick import HostTick, HostTickInForce
from blizzard.runner.operator.attachments import AttachmentService
from blizzard.runner.operator.requeue import RequeueService
from blizzard.runner.process.child_env import ChildEnv, IToolProfile, ToolProfileHolder
from blizzard.runner.process.child_processes import IChildProcesses
from blizzard.runner.process.internal.linux_process_probe import LinuxProcessProbe
from blizzard.runner.public_origins import HubOrigin
from blizzard.runner.runtime import (
    StoreResetRefused,
    runner_store_migrations,
    set_aside_sqlite,
    sqlite_store_file,
    sqlite_url,
)
from blizzard.runner.selftest.internal.subprocess_scratch_git import SubprocessScratchGit
from blizzard.runner.selftest.service import SelfTestService
from blizzard.runner.settings.authoring import HostSettingsApplication, RunnerSettingsAuthoring
from blizzard.runner.settings.ports import IWakeDrivers, IWriteHostSettings, IWriteRunnerSettings
from blizzard.runner.settings_reader import HostApplyJudge, RunnerEntriesJudge, RunnerSettingsReader
from blizzard.runner.status.invariants import HostInvariantCheck
from blizzard.runner.status.view import RunnerStatusService
from blizzard.runner.store.errors import RunnerStoreErrorFactory
from blizzard.runner.store.internal.host_record_store import HostSubscriptionStore, HostWorkspaceStore
from blizzard.runner.store.internal.host_settings_apply_store import HostSettingsApplyStore
from blizzard.runner.store.internal.host_settings_store import HostSettingsStore
from blizzard.runner.store.internal.settings_store import RunnerSettingsStore
from blizzard.runner.store.runner_bound import RunnerBoundConnections, SettingsSeedClock
from blizzard.runner.store.runner_guard import install_runner_guard
from blizzard.runner.store.scoped import RunnerStoreConnections
from blizzard.runner.store.wiring import (
    build_host_stores,
    hub_token_store,
    runner_admission_store,
    runner_row_removal_store,
    runner_store_bundle,
    runner_transfer_store,
    settings_adapters,
)
from blizzard.runner.store.wiring import host_stores as _build_host_stores
from blizzard.runner.stores import (
    HostReadStores,
    HostStores,
    IRunnerAudit,
    IRunnerBinding,
    RunnerReadStores,
    RunnerStores,
)
from blizzard.runner.subscriptions.bindings import ISubscriptionBindings
from blizzard.runner.subscriptions.internal.usage_http_client import LazyUsageHttpClient
from blizzard.runner.throttle.floor_clear import RunnerFloorClearService
from blizzard.runner.throttle.pause import PauseService
from blizzard.runner.throttle.usage_limits import IWriteSubscriptionUsageLimitRepository
from blizzard.runner.tracing.attributes import resource_attributes
from blizzard.runner.tracing.platform import (
    PLATFORM_INSTRUMENTATION_SCOPE,
    PLATFORM_INSTRUMENTATION_SCOPE_VERSION,
    host_stamp,
    identity_stamp,
)
from blizzard.runner.tracing.received_export import (
    DisabledReceivedTelemetryExport,
    IReceivedTelemetryExport,
    build_received_telemetry_export,
)
from blizzard.runner.tracing.receiver_limits import ReceiverBounds, ReceiverCounter, SpanRateLimiter
from blizzard.runner.tracing.receiving import ReceiverTracing, ReceiverTracingInForce, TelemetryReceiver
from blizzard.runner.tracing.replay import LeaseTraceReplay, ReplayTracingConfig
from blizzard.runner.tracing.status import LeaseTraceStatusReader
from blizzard.runner.tracing.sweep import LeaseTraceSweep, announce_rejected_tracing
from blizzard.runner.transcripts.internal.harness_transcript_repositories import HarnessTranscriptRepositories
from blizzard.runner.transcripts.internal.http_archived_transcript_repository import HttpArchivedTranscriptRepository
from blizzard.runner.transcripts.service import TranscriptService
from blizzard.runner.transfer.host_files import IHostFiles
from blizzard.runner.transfer.hosts import (
    DeclaredBinding,
    DeclaredSubscription,
    DeclaredWorkspace,
    HeldRecords,
    HostDeclarations,
    IngestHost,
    ISourceHosts,
    RunnerDeclaration,
    SourceHost,
)
from blizzard.runner.transfer.ingest import IHereRecords, IHostCiphers, IIngestStores, ITokenFiles, RunnerIngest
from blizzard.runner.transfer.internal.host_files import HostFiles
from blizzard.runner.transfer.refusals import SourceUnsupported
from blizzard.runner.transfer.rows import HostIngest, IRunnerRowRemoval, IRunnerTransfer
from blizzard.runner.transfer.runner_stores import HeldBinding, IRunnerBoundStores, RunnerStoreView
from blizzard.runner.transfer.source import SQLITE_HEADER, DirectoryState, SourceKind, classify_source
from blizzard.runner.usage.repository import (
    IReadExternalUsageRepository,
    IReadHostLaneRepository,
    IReadUsageRepository,
    IWriteExternalUsageAttemptRepository,
    IWriteExternalUsageRepository,
    IWriteHostLaneRepository,
)


def _receiver_tracing(host: HostConfig | RunnerConfig) -> ReceiverTracing:
    return ReceiverTracing(
        worker_programs=host.tracing.worker_programs,
        harness_telemetry=host.tracing.harness_telemetry,
        mapped_services=host.tracing.worker_program_services,
    )


class HostRunnerRoster:
    """The runners currently held by a host, read by host-scoped passes."""

    def __init__(self) -> None:
        self._runners: tuple[RunnerProcess, ...] = ()
        self.lock = threading.RLock()
        self.claims: dict[str, _RunnerClaim] = {}

    def current(self) -> tuple[RunnerProcess, ...]:
        return self._runners

    def hold(self, runners: tuple[RunnerProcess, ...]) -> None:
        self._runners = runners


@dataclass
class HostProcess:
    """The per-host graph: the pieces one daemon shares across every runner it hosts, and the runners themselves.

    The host reaches a runner only through :attr:`runners`; a runner reaches the host it was built over. Stop every
    serving thread before closing; runner graphs close before the process scope and its owned resources.
    """

    engine: Engine
    readiness: ReadinessService
    host_stores: HostStores
    listeners: Listeners
    events: EventBroker | None
    clock: IClock
    #: What every runner on the host measures its harnesses' deadlines and delays on — a time source, holding no state.
    monotonic_clock: IMonotonicClock
    #: The host's local zone, with its daylight-saving rules, that the schedule lever reads the wall clock in.
    zone: tzinfo
    process: LinuxProcessProbe
    #: The one launch seam every child of the host and its runners goes through.
    children: IChildProcesses
    #: The worker telemetry receiver over the host's limiters, tallies and export — one per host, so every reader and
    #: writer of those counters shares them; each export names the runner it arrived under.
    telemetry_receiver: TelemetryReceiver
    #: The current host pass and subscriptions in force.
    tick_in_force: HostTickInForce[SubscriptionDeclaration]
    #: The runner half of the invariant checker over every runner on the host, one run at a time.
    invariants: HostInvariantCheck
    #: The one HTTP client every declared subscription's sampler shares, built on first use and closed with the host.
    usage_http_client: LazyUsageHttpClient
    #: Every flag the fleet declares, and the host's own resolved answer — what its ``GET /api/flags`` publishes.
    flag_registry: FlagRegistry
    flags: Flags
    infrastructure: OwnedChild = field(repr=False)
    #: Each runner's sealed hub token under the host's key — the host's one instance, which mints only on a seal.
    hub_tokens: HubTokens
    #: Platform spans — disabled unless a handle is supplied; every collaborator opens spans through it.
    platform_tracing: IPlatformTracing = field(default_factory=DisabledPlatformTracing)
    #: Where admitted metrics and logs leave — disabled unless a handle is supplied.
    received_telemetry: IReceivedTelemetryExport = field(default_factory=DisabledReceivedTelemetryExport)
    runner_roster: HostRunnerRoster = field(default_factory=HostRunnerRoster)
    #: The runners the host file declares that were left unbuilt by their own errors; the host serves without them.
    halted: tuple[HaltedRunner, ...] = ()
    #: Who this host is at its hub; seeded from the store at boot, and handed the identity once it is first recorded.
    host_identity: HostIdentityHolder = field(default_factory=HostIdentityHolder)
    #: The host registration step's latest outcome — unregistered on a host with no host token.
    host_registration: HostRegistrationHolder = field(
        default_factory=lambda: HostRegistrationHolder.for_host(registered=False)
    )
    #: The host's own hub calls over that client — ``None`` on a host with no host token.
    host_hub: IHostHubClient | None = None
    #: The tool profile every host tool child launches under — the workspaces' ``git`` and ``winter``, credential
    #: renewal, the selftest's scratch ``git`` — set by the host tick from its snapshot.
    tool_profile: ToolProfileHolder = field(default_factory=lambda: ToolProfileHolder(ChildEnv(())))
    #: Whether the host tick's registration step recorded a runner retired, so the same pass drains it.
    retirements: RetirementNotices = field(default_factory=RetirementNotices)
    infrastructure_transferred: bool = field(default=False, repr=False)
    root_close: Callable[[], None] | None = field(default=None, repr=False)

    def registered(self) -> bool:
        """Whether the host holds a host token: it reports itself, and its roster with it, so its runners declare
        no subscriptions of their own."""
        return self.host_registration.current().registered()

    @property
    def runners(self) -> tuple[RunnerProcess, ...]:
        return self.runner_roster.current()

    @runners.setter
    def runners(self, runners: tuple[RunnerProcess, ...]) -> None:
        self.runner_roster.hold(runners)

    def halted_runners(self) -> tuple[HaltedRunner, ...]:
        """The runners halted now — read on each call, since a host's runner set changes while it runs."""
        return self.halted

    def close(self) -> None:
        if self.infrastructure_transferred:
            return
        if self.root_close is not None:
            self.root_close()
            return
        self.infrastructure.close()


@dataclass(frozen=True)
class RunnerProcess:
    """One runner's own graph over a :class:`HostProcess`: its bound stores, identity and harnesses, composed in the
    runner's child, which owns their resources and closes them."""

    host: HostProcess
    #: The configuration this runner was built from.
    config: RunnerConfig
    #: This runner's connections over the host's engine, bound to the runner it is.
    connections: RunnerStoreConnections
    stores: RunnerStores
    #: The one host-kind write a runner holds, over ``connections``: an unregistered host's sampled attempt, whose
    #: outbound report is this runner's row.
    external_usage_attempts: IWriteExternalUsageAttemptRepository
    harness_sets: HarnessSets
    #: Whether OpenTelemetry's own variables enable lease tracing, read once for this runner.
    trace_settings: TracingSettings
    #: The lease-trace sweep — ``None`` unless tracing is enabled.
    trace_sweep: LeaseTraceSweep | None
    #: The operator's replay over the same assembly and exporter.
    trace_replay: LeaseTraceReplay
    #: Who this runner is at its hub; seeded from the store at boot and refreshed by every registration.
    identity: RunnerIdentityHolder
    #: Whether this runner has verified its token names the configured runner — unchecked from start.
    identity_verdict: IdentityVerdictHolder
    #: Records this runner's retirement once its own token is refused as retired — the host tick's.
    retirement: RetiredRunnerWatch
    #: The token every runner->hub client presents — taken up again from the store whenever its row's revision moves.
    hub_token: HubTokenHolder
    #: The host's broker, stamping this runner's id on every runner-scoped event; ``None`` on a host with none.
    events: IRunnerEventPublisher | None
    #: This runner's own resolved flags: its ``runner`` flags at the host's overrides, and its ``fleet`` flags as its
    #: hub last answered them.
    flags: FlagsHolder
    #: The hub's version and window, as this runner's latest registration reply answered them.
    hub_version: HubVersionHolder
    settings_reader: RunnerSettingsReader | None = None
    #: The seed of this runner's settings record, built beside ``settings_reader`` over the same entry.
    settings_seed: ISeedRunnerSettings | None = None
    harness_key: Callable[[RunnerConfig], HarnessAssemblyKey] | None = None

    @property
    def harnesses(self) -> HarnessRegistry:
        return self.harness_sets.current.registry

    @property
    def health(self) -> HarnessHealthCache:
        return self.harness_sets.current.health

    @property
    def harness_telemetry(self) -> HarnessTelemetryPlan:
        return self.harness_sets.current.telemetry

    @property
    def runner_id(self) -> str:
        """The hub id this runner is configured with, which its stores are bound to."""
        return self.connections.bound_runner_id()

    @property
    def engine(self) -> Engine:
        return self.host.engine

    @property
    def clock(self) -> IClock:
        return self.host.clock

    @property
    def process(self) -> LinuxProcessProbe:
        return self.host.process

    @property
    def children(self) -> IChildProcesses:
        return self.host.children

    @property
    def received_telemetry(self) -> IReceivedTelemetryExport:
        return self.host.received_telemetry

    @property
    def telemetry_receiver(self) -> TelemetryReceiver:
        return self.host.telemetry_receiver

    @property
    def span_limiter(self) -> SpanRateLimiter:
        return self.host.telemetry_receiver.span_limiter

    @property
    def receiver_counter(self) -> ReceiverCounter:
        return self.host.telemetry_receiver.span_counter

    @property
    def harness_span_counter(self) -> ReceiverCounter:
        return self.host.telemetry_receiver.harness_span_counter

    @property
    def metric_bounds(self) -> ReceiverBounds:
        return self.host.telemetry_receiver.metric_bounds

    @property
    def log_bounds(self) -> ReceiverBounds:
        return self.host.telemetry_receiver.log_bounds

    @property
    def harness_telemetry_names(self) -> tuple[HarnessTelemetryNames, ...]:
        return self.host.telemetry_receiver.telemetry_names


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


def bound_spawn_roots(config: RunnerConfig, workspaces: IWorkspaceSpawnRoots) -> tuple[str, ...]:
    """The distinct spawn roots of the workspaces ``config``'s runner binds — what its health probes and
    ambient-conflict checks run over."""
    return tuple(dict.fromkeys(workspaces.spawn_root(workspace.id) for workspace in config.bound_workspaces))


#: How long the runner's shutdown waits for buffered platform spans to leave.
PLATFORM_TRACING_SHUTDOWN_SECONDS = 3.0


def build_runner_platform_tracing(
    config: RunnerConfig, environ: Mapping[str, str] | None = None, *, identity: ICurrentRunnerIdentity | None = None
) -> IPlatformTracing:
    """The handle ``[tracing]`` and the OTLP environment decide. With ``identity``, every span it records carries
    the id and name ``identity`` answers as it starts, and none is exported before that runner's first
    registration; without, a span carries the runner stamp of what opened it or of its parent — a runner's tick
    tracer, a request under a runner's prefix — and one with neither, the host's own, carries no runner identity."""
    env = os.environ if environ is None else environ
    return build_platform_tracing(
        config.tracing,
        env,
        resource=resource_attributes(env, __version__),
        scope=PLATFORM_INSTRUMENTATION_SCOPE,
        scope_version=PLATFORM_INSTRUMENTATION_SCOPE_VERSION,
        stamp=identity_stamp(identity) if identity is not None else host_stamp(),
    )


def build_runner_received_telemetry(
    config: RunnerConfig, monotonic_clock: IMonotonicClock, environ: Mapping[str, str] | None = None
) -> IReceivedTelemetryExport:
    """The handle Claude Code's received metrics and logs leave through: off unless ``[tracing]
    harness_telemetry`` and platform tracing are both on."""
    env = os.environ if environ is None else environ
    return build_received_telemetry_export(
        config.tracing, env, resource=resource_attributes(env, __version__), monotonic_clock=monotonic_clock
    )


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


def _hub_token_store(engine: Engine) -> IWriteHubTokenRepository:
    return hub_token_store(RunnerStoreConnections(engine, RunnerStoreErrorFactory(get_logger("blizzard.runner.store"))))


def build_sealing_hub_tokens(engine: Engine, root: Path, *, environ: Mapping[str, str], clock: IClock) -> HubTokens:
    """The host's sealed runner tokens under the key it seals under, its first generation minted when it holds none;
    refuses as :func:`~blizzard.runner.host_keys.sealing_key_provider` does."""
    return _sealing_hub_tokens(_hub_token_store(engine), root, environ=environ, clock=clock)


def _sealing_hub_tokens(
    repository: IWriteHubTokenRepository, root: Path, *, environ: Mapping[str, str], clock: IClock
) -> HubTokens:
    return HubTokens(repository, host_token_keys(environ, HostLayout(root), repository), clock).ready_to_seal()


def runner_settings_store_factory(engine: Engine) -> RunnerSettingsStoreFactory:
    """The runner-bound identity and settings stores over ``engine``, built per runner as
    :func:`build_settings_stores` builds them."""
    errors = RunnerStoreErrorFactory(get_logger("blizzard.runner.store"))
    return RunnerSettingsStoreFactory(
        lambda runner_id: build_settings_stores(engine, errors=errors, runner_id=runner_id)
    )


def build_hosted_runner_seeder(
    config: HostConfig, engine: Engine, *, environ: Mapping[str, str], clock: IClock
) -> HostedRunnerSeeder:
    """The seeder of a stopped-host start over ``engine``, which the caller owns: its host settings read over the
    host's stores, its tokens sealed as :func:`build_sealing_hub_tokens` seals, the sealer built only as it seeds."""
    stores = build_host_stores(engine, errors=RunnerStoreErrorFactory(get_logger("blizzard.runner.store")), clock=clock)
    return HostedRunnerSeeder(
        config,
        HostSettingsReader(config, stores.settings, stores.pass_snapshot),
        functools.partial(_sealing_hub_tokens, stores.hub_tokens, config.root, environ=environ, clock=clock),
        runner_settings_store_factory(engine),
    )


def stored_hub_token(engine: Engine, root: Path, runner_id: str, *, environ: Mapping[str, str]) -> StoredToken:
    """``runner_id``'s stored-token outcome, read without minting the host's key: a row with no key to open it is
    unreadable. A malformed key variable raises :class:`ConfigError`."""
    store = _hub_token_store(engine)
    cipher = host_token_keys(environ, HostLayout(root), store).opening()
    return StoredToken.of(store.sealed(runner_id), cipher)


@dataclass(frozen=True)
class RunnerChildStores:
    """What a runner is composed over, each bound to it."""

    stores: RunnerStores
    connections: RunnerStoreConnections
    #: The one host-kind write a runner holds, over ``connections``.
    external_usage_attempts: IWriteExternalUsageAttemptRepository


def runner_child_stores(
    stores: RunnerStores,
    connections: RunnerBoundConnections,
    external_usage_attempts: IWriteExternalUsageAttemptRepository,
) -> RunnerChildStores:
    """A runner child's registered stores, together."""
    return RunnerChildStores(stores, connections, external_usage_attempts)


def settings_seed_clock() -> SettingsSeedClock:
    """The system clock, under the role the settings seeded for a named runner are stamped by."""
    return SettingsSeedClock(SystemClock())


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
    extend: Callable[[LegacyRegistry], None] | None = None,
    extra_values: ScopeValues | None = None,
    store_hosts: bool = False,
) -> HostProcess:
    """The host graph from its file, with no runner yet, its records reconciled; ``halted`` it keeps to report.
    ``trace_platform`` builds the tracing handles config and ``environ`` decide, else the given ones are used.
    ``tcp_socket`` is a listener already bound at the port; ``monotonic_clock`` defaults to the system's. With
    ``store_hosts``, the host's tick starts each runner its store comes to host. Disposes partial resources on
    failure."""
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
    )
    try:
        resolver = graph.infrastructure.resolver
        reader = resolver.get(HostSettingsReader)
        in_force = resolver.get(HostSettingsInForce)
        records = resolver.get(HostRecordsReconcile | None)
        if graph.readiness.evaluate().ready:
            effective = in_force.take()
            # Before any runner resumes: a retired workspace's provider releases what it holds.
            if records is not None and in_force.taken is not None:
                records.run(effective, in_force.taken)
        # Host entries read on use: each worker export is admitted under the host record's current revision.
        resolver.get(ReceiverTracingInForce).hold(reader.live(_receiver_tracing))
        graph.halted = tuple(halted)
        graph.readiness = HostReadiness(
            reader=graph.readiness.reader,
            expected_revision=graph.readiness.expected_revision,
            halted=graph.halted_runners,
        )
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
    extend: Callable[[LegacyRegistry], None] | None = None,
    extra_values: ScopeValues | None = None,
) -> HostProcess:
    """The host a standalone command builds for one runner, from that runner's ``config``, with no runner on it yet;
    its settings reader reads over ``host_config``, and it holds no settings in force. ``host_token`` is the host's own
    credential. The other arguments are :func:`build_host_process`'s."""
    return _build_host_graph(
        config,
        host_config=host_config,
        settings_in_force=False,
        store_hosts=False,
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


class IRunnerResume(Protocol):
    """One runner's restart-resume hooks, over its own store."""

    def on_startup(self) -> int: ...
    def recover_takeovers(self) -> int: ...
    def reconcile_sessions(self) -> int: ...
    def on_shutdown(self) -> int: ...


class IWiredRunner(Protocol):
    """One runner's served routes and stepper, as the app wired them."""

    def quiesce(self) -> None:
        """Wait out the runner's in-flight pass."""
        ...

    def close(self) -> None:
        """Close its stepper and the hub clients its routes own."""
        ...


class IRunnerDrivers(Protocol):
    """One runner's timed drivers — none on a ``stepped`` host."""

    def start(self) -> None: ...
    def stop(self) -> None: ...


class NoDrivers:
    """The drivers of a runner on a ``stepped`` host, which passes only on request."""

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None


@domain_model
@dataclass(frozen=True)
class StartupNote:
    """What one of a runner's startup steps did: its event, the runner, and how many it touched — the operator's
    sentence in :attr:`message`, the fields a log consumer filters on in the rest."""

    event: str
    runner_id: str
    count: int
    message: str


class IRunnerStart[W: IWiredRunner, R: IRunnerResume](Protocol):
    """The seams starting a runner reaches beyond composition: the app's wiring and registry, and the loop's resume
    hooks, scratch reconcile and drivers — injected, since composition imports neither."""

    def resume(self, runner: RunnerProcess) -> R:
        """``runner``'s restart-resume hooks."""
        ...

    def reconcile_scratch(self, runner: RunnerProcess) -> None:
        """Reconcile ``runner``'s worker scratch before it can spawn."""
        ...

    def announce(self, note: StartupNote) -> None:
        """Tell the operator what a startup step did."""
        ...

    def wire(self, runner: RunnerProcess, child: OwnedChild | None) -> W:
        """Wire ``runner``'s routes and its stepper, resolved from ``child``, not yet served."""
        ...

    def serve(self, runner: RunnerProcess, wired: W) -> None:
        """Serve ``wired`` in the app's registry."""
        ...

    def withdraw(self, runner_id: str) -> None:
        """Stop serving ``runner_id``, which then answers ``404``."""
        ...

    def halt(self, runner: HaltedRunner) -> None:
        """Hold ``runner`` halted in the app's registry, its routes answering ``503`` with its reasons."""
        ...

    def drive(self, runner: RunnerProcess, wired: W) -> IRunnerDrivers:
        """Start ``runner``'s drivers; none on a ``stepped`` host."""
        ...


@dataclass
class LiveRunner[W: IWiredRunner, R: IRunnerResume]:
    """One runner the host runs: its graph and resume hooks, then its wiring and drivers once it is served."""

    runner: RunnerProcess
    resume: R
    wired: W | None = None
    drivers: IRunnerDrivers | None = None
    #: Its child scope; ``None`` under a set bound to no parent scope.
    child: OwnedChild | None = None
    #: Whether its startup steps ran, so its shutdown marks its in-flight leases.
    started_up: bool = False
    drivers_stopped: bool = False
    quiesced: bool = False

    @property
    def runner_id(self) -> str:
        return self.runner.runner_id


@dataclass
class _RunnerClaim:
    owner: object
    runner: RunnerProcess | None = None
    child: OwnedChild | None = None
    booting: bool = False
    opening: bool = False

    def matches(self, runner: RunnerProcess | None, child: OwnedChild | None) -> bool:
        return (runner is not None and self.runner is runner) or (child is not None and self.child is child)


class HostRunnerSet[W: IWiredRunner, R: IRunnerResume]:
    """The host's live runners. Every change to ``host.runners``, the app's registry and each runner's drivers and
    clients goes through here, under one lock, so the host tick and a request never see a runner half-placed.

    It alone opens and closes runner children. Bound to no parent scope, it opens none."""

    def __init__(self, host: HostProcess) -> None:
        self.host = host
        self._lock = threading.RLock()
        self._roster = host.runner_roster
        self._roster_lock = self._roster.lock
        self._live: dict[str, LiveRunner[W, R]] = {}
        self._parent: OwnedChild | None = None
        self._eager: tuple[type[Any], ...] = ()
        self._child_values = ScopeValues()
        self._closed = False
        self._closed_graphs: dict[int, weakref.ReferenceType[RunnerProcess]] = {}
        self._children: dict[int, tuple[OwnedChild, RunnerProcess | None]] = {}
        self._condition = threading.Condition(self._lock)
        self._opening: dict[int, int] = {}
        self._closing_graphs: dict[int, int] = {}
        self._retiring: dict[int, int] = {}
        self._retirement_locks: dict[str, threading.RLock] = {}
        self._retirement_owners: dict[str, int] = {}
        self._closing_all: int | None = None
        self._stopping: int | None = None

    def bind(
        self,
        parent: OwnedChild,
        *,
        eager: Sequence[type[Any]] = (),
        child_values: ScopeValues | None = None,
    ) -> None:
        """Open runner children beneath the borrowed ``parent`` from now on, building ``eager`` as each opens."""
        self._parent = parent
        self._eager = tuple(eager)
        self._child_values = child_values or ScopeValues()

    def active_on_this_thread(self) -> bool:
        """Whether closing the parent here would run ahead of this thread's own set operation."""
        thread = threading.get_ident()
        return (
            thread in self._opening
            or thread in self._retiring
            or thread in tuple(self._closing_graphs.values())
            or self._closing_all == thread
            or self._stopping == thread
        )

    def open_runner(self, built: BuiltRunner) -> OwnedChild | None:
        """A new child scope for ``built``, owned by its runner id, with the eager types built; ``None`` when unbound.

        A child whose eager types fail is closed before the failure is raised. Refused after :meth:`close_all`."""
        thread = threading.get_ident()
        with self._condition:
            if self._closed:
                raise RuntimeError(f"runner {built.id}: the host's runners are closed")
            if self._parent is None:
                return None
            self._opening[thread] = self._opening.get(thread, 0) + 1
        try:
            child = open_child(
                self._parent,
                lifetime=Lifetime.RUNNER,
                owner=built.id,
                values=ScopeValues((supply(port(BuiltRunner), built), *self._child_values.items)),
            )
            with self._lock:
                self._children[id(child)] = (child, None)
            try:
                for dependency_type in self._eager:
                    dependency = child.resolver.get(dependency_type)
                    if dependency_type is RunnerProcess:
                        with self._lock:
                            self._children[id(child)] = (child, dependency)
            except BaseException as failure:
                with self._lock:
                    _, runner = self._children.get(id(child), (child, None))
                close_after(functools.partial(self.close_graph, runner, child, exception=failure), failure)
                raise
            return child
        finally:
            with self._condition:
                self._opening[thread] -= 1
                if not self._opening[thread]:
                    del self._opening[thread]
                self._condition.notify_all()

    def open_composed(
        self, built: BuiltRunner, *, reservation: _RunnerClaim | None = None
    ) -> tuple[RunnerProcess, OwnedChild]:
        """Open ``built``'s child and read the runner it composes; a failure closes the child. Refused unbound."""
        thread = threading.get_ident()
        with self._condition:
            if self._closed:
                raise RuntimeError(f"runner {built.id}: the host's runners are closed")
            self._opening[thread] = self._opening.get(thread, 0) + 1
        claim = reservation if reservation is not None else _RunnerClaim(self)
        try:
            with self._roster_lock:
                if reservation is None:
                    if built.id in self._roster.claims or any(r.runner_id == built.id for r in self.host.runners):
                        raise RuntimeError(f"runner {built.id}: already held by the host")
                    self._roster.claims[built.id] = claim
                elif self._roster.claims.get(built.id) is not claim or claim.opening:
                    raise RuntimeError(f"runner {built.id}: already held by the host")
                claim.opening = True
            child = self.open_runner(built)
            if child is None:
                raise RuntimeError(f"runner {built.id}: the host's runners open no child")
            with self._roster_lock:
                claim.child = child
            try:
                runner = child.resolver.get(RunnerProcess)
                with self._roster_lock:
                    claim.runner = runner
                with self._lock:
                    self._children[id(child)] = (child, runner)
                return runner, child
            except BaseException as failure:
                close_after(functools.partial(self.close_graph, None, child, exception=failure), failure)
                raise
        except BaseException:
            with self._roster_lock:
                if self._roster.claims.get(built.id) is claim:
                    del self._roster.claims[built.id]
            raise
        finally:
            with self._condition:
                self._opening[thread] -= 1
                if not self._opening[thread]:
                    del self._opening[thread]
                self._condition.notify_all()

    def close_graph(
        self, runner: RunnerProcess | None, child: OwnedChild | None, *, exception: BaseException | None = None
    ) -> None:
        """Close one runner's child, whose resources close in reverse construction order. ``runner`` is ``None`` for
        a child opened for a runner that was never composed."""
        thread = threading.get_ident()
        with self._roster_lock:
            if runner is not None:
                claim = self._roster.claims.get(runner.runner_id)
                if claim is not None and claim.owner is not self and claim.runner is runner:
                    return
        keys = tuple(id(value) for value in (runner, child) if value is not None)
        with self._condition:
            while any(key in self._closing_graphs and self._closing_graphs[key] != thread for key in keys):
                self._condition.wait()
            if any(self._closing_graphs.get(key) == thread for key in keys):
                return
            if runner is not None:
                if id(runner) in self._closed_graphs:
                    return
                runner_key = id(runner)

                def forget(ref: weakref.ReferenceType[RunnerProcess]) -> None:
                    with self._lock:
                        if self._closed_graphs.get(runner_key) is ref:
                            del self._closed_graphs[runner_key]

                self._closed_graphs[runner_key] = weakref.ref(runner, forget)
            for key in keys:
                self._closing_graphs[key] = thread
            if child is not None:
                self._children.pop(id(child), None)
        try:
            if child is not None:
                if exception is None:
                    child.close()
                else:
                    child.close(exception)
        finally:
            with self._roster_lock:
                for runner_id, claim in tuple(self._roster.claims.items()):
                    if (
                        claim.owner is self
                        and not claim.booting
                        and runner_id not in self._live
                        and claim.matches(runner, child)
                    ):
                        del self._roster.claims[runner_id]
            with self._condition:
                for key in keys:
                    del self._closing_graphs[key]
                self._condition.notify_all()

    def live(self) -> tuple[LiveRunner[W, R], ...]:
        """Every live runner, in the host's runner order."""
        with self._lock:
            ids = [runner.runner_id for runner in self.host.runners if runner.runner_id in self._live]
            return tuple(self._live[key] for key in (*ids, *(key for key in self._live if key not in ids)))

    def get(self, runner_id: str) -> LiveRunner[W, R] | None:
        with self._lock:
            return self._live.get(runner_id)

    def running(self) -> frozenset[str]:
        with self._lock:
            return frozenset(self._live)

    def place(self, live: LiveRunner[W, R]) -> None:
        """Hold ``live`` live, its runner among the host's runners. Refused after :meth:`close_all`, which would
        never close it: its caller still owns it."""
        runner = live.runner
        with self._lock:
            if self._closed:
                raise RuntimeError(f"runner {runner.runner_id}: the host's runners are closed")
            with self._roster_lock:
                claim = self._roster.claims.get(runner.runner_id)
                if (
                    (claim is not None and (claim.owner is not self or claim.runner is not runner))
                    or (runner.runner_id in self._live)
                    or any(held.runner_id == runner.runner_id and held is not runner for held in self.host.runners)
                ):
                    raise RuntimeError(f"runner {runner.runner_id}: already held by the host")
                if claim is None:
                    self._roster.claims[runner.runner_id] = _RunnerClaim(self, runner, live.child)
                self._live[runner.runner_id] = live
                if all(held.runner_id != runner.runner_id for held in self.host.runners):
                    self.host.runners = (*self.host.runners, runner)
                self.host.halted = tuple(halted for halted in self.host.halted if halted.id != runner.runner_id)

    def reserve_graph(self, runner: RunnerProcess, child: OwnedChild | None) -> None:
        """Claim a precomposed graph before any of its wiring runs."""
        with self._roster_lock:
            claim = self._roster.claims.get(runner.runner_id)
            if claim is not None:
                if (
                    claim.owner is self
                    and claim.runner is runner
                    and not claim.booting
                    and runner.runner_id not in self._live
                ):
                    claim.booting = True
                    return
                raise RuntimeError(f"runner {runner.runner_id}: already held by the host")
            if any(held.runner_id == runner.runner_id and held is not runner for held in self.host.runners):
                raise RuntimeError(f"runner {runner.runner_id}: already held by the host")
            self._roster.claims[runner.runner_id] = _RunnerClaim(self, runner, child, booting=True)

    def finish_boot(self, runner: RunnerProcess) -> None:
        with self._roster_lock:
            claim = self._roster.claims.get(runner.runner_id)
            if claim is not None and claim.owner is self and claim.runner is runner:
                claim.booting = False
                if runner.runner_id not in self._live:
                    del self._roster.claims[runner.runner_id]

    def claimed(self, runner_id: str) -> bool:
        with self._roster_lock:
            return runner_id in self._roster.claims

    @contextlib.contextmanager
    def reserve_batch(self, ids: Sequence[str]) -> Generator[dict[str, _RunnerClaim]]:
        """Reserve a whole boot batch before composing any runner."""
        with self.starting() as admitted:
            if not admitted:
                raise RuntimeError("the host's runners are closed")
            with self._roster_lock:
                held = set(self._roster.claims) | {runner.runner_id for runner in self.host.runners}
                for runner_id in ids:
                    if runner_id in held:
                        raise RuntimeError(f"runner {runner_id}: already held by the host")
                    held.add(runner_id)
                claims = {runner_id: _RunnerClaim(self) for runner_id in ids}
                self._roster.claims.update(claims)
            try:
                yield claims
            finally:
                with self._roster_lock:
                    for runner_id, claim in claims.items():
                        if self._roster.claims.get(runner_id) is claim and claim.runner is None:
                            del self._roster.claims[runner_id]

    @contextlib.contextmanager
    def unclaimed(self, runner_id: str) -> Generator[bool]:
        """Keep a roster mutation behind any claim for this id."""
        with self._roster_lock:
            yield runner_id not in self._roster.claims

    def remove(self, runner_id: str) -> LiveRunner[W, R] | None:
        """Drop ``runner_id`` from the host's runners; the live runner it was, if any."""
        with self._lock:
            live = self._live.pop(runner_id, None)
            with self._roster_lock:
                if live is not None:
                    self.host.runners = tuple(runner for runner in self.host.runners if runner is not live.runner)
                    claim = self._roster.claims.get(runner_id)
                    if claim is not None and claim.owner is self and claim.runner is live.runner:
                        del self._roster.claims[runner_id]
            return live

    def serve(self, live: LiveRunner[W, R], start: IRunnerStart[W, R]) -> None:
        """Wire ``live``'s routes and stepper, then serve it and start its drivers as one change."""
        with self.starting() as admitted:
            if not admitted:
                raise RuntimeError(f"runner {live.runner_id}: the host's runners are closed")
            wired = start.wire(live.runner, live.child)
            with self._lock:
                live.wired = wired
                start.serve(live.runner, wired)
                live.drivers = start.drive(live.runner, wired)

    @contextlib.contextmanager
    def starting(self) -> Generator[bool]:
        """Keep shutdown behind startup or wiring until the runner is fully placed or served."""
        thread = threading.get_ident()
        with self._condition:
            admitted = not self._closed
            if admitted:
                self._opening[thread] = self._opening.get(thread, 0) + 1
        try:
            yield admitted
        finally:
            if admitted:
                with self._condition:
                    self._opening[thread] -= 1
                    if not self._opening[thread]:
                        del self._opening[thread]
                    self._condition.notify_all()

    def abandon(self, runner_id: str, start: IRunnerStart[W, R]) -> None:
        """Undo a start that failed after its runner was placed: withdraw it, stop and close what it got, and drop it
        from the host's runners. Its graph closes before its wiring. Its sealed token stays — it is not retired."""
        with self.retire_one(runner_id) as live:
            if live is None:
                return
            start.withdraw(runner_id)
            # Unwound last-registered first: the drivers, then the graph, then the wiring.
            with contextlib.ExitStack() as closing:
                closing.callback(self.remove, runner_id)
                if live.wired is not None:
                    closing.callback(live.wired.close)
                closing.callback(self.close_graph, live.runner, live.child)
                if live.drivers is not None:
                    closing.callback(live.drivers.stop)

    @contextlib.contextmanager
    def retiring(self) -> Generator[bool]:
        """Keep shutdown behind a whole removal, including work before its graph closes."""
        thread = threading.get_ident()
        with self._condition:
            admitted = not self._closed
            if admitted:
                self._retiring[thread] = self._retiring.get(thread, 0) + 1
        try:
            yield admitted
        finally:
            if admitted:
                with self._condition:
                    self._retiring[thread] -= 1
                    if not self._retiring[thread]:
                        del self._retiring[thread]
                    self._condition.notify_all()

    @contextlib.contextmanager
    def retire_one(self, runner_id: str) -> Generator[LiveRunner[W, R] | None]:
        """Serialize retirement of the live graph observed by this caller."""
        with self.retiring() as admitted:
            if not admitted:
                yield None
                return
            with self._lock:
                live = self._live.get(runner_id)
                lock = self._retirement_locks.setdefault(runner_id, threading.RLock())
            with lock:
                thread = threading.get_ident()
                if self._retirement_owners.get(runner_id) == thread:
                    yield None
                    return
                self._retirement_owners[runner_id] = thread
                try:
                    yield live if live is not None and self.get(runner_id) is live else None
                finally:
                    del self._retirement_owners[runner_id]

    def halted(self) -> tuple[HaltedRunner, ...]:
        """The host's halted runners now."""
        return self.host.halted

    def halt(self, halted: HaltedRunner) -> None:
        """Hold ``halted`` among the host's halted runners, in place of any of its id."""
        with self._roster_lock:
            self.host.halted = (*(held for held in self.host.halted if held.id != halted.id), halted)

    def unhalt(self, runner_id: str) -> None:
        """Stop holding ``runner_id`` among the host's halted runners."""
        with self._roster_lock:
            self.host.halted = tuple(held for held in self.host.halted if held.id != runner_id)

    def stop_all(self, *, mark: bool) -> list[str]:
        """Stop every live runner's drivers, wait out its in-flight pass, then — with ``mark`` — mark its in-flight
        leases for restart-resume and drain their workers; the shutdown's messages. Its graph and wiring stay for
        :meth:`close_all`."""
        thread = threading.get_ident()
        with self._condition:
            while self._stopping is not None and self._stopping != thread:
                self._condition.wait()
            if self._stopping == thread:
                return []
            self._stopping = thread
        try:
            return self._stop_all(mark=mark)
        finally:
            with self._condition:
                self._stopping = None
                self._condition.notify_all()

    def _stop_all(self, *, mark: bool) -> list[str]:
        said: list[str] = []
        live = self.live()
        failure: BaseException | None = None
        for runner in reversed(live):
            if runner.drivers is not None and not runner.drivers_stopped:
                runner.drivers_stopped = True
                try:
                    runner.drivers.stop()
                except BaseException as cleanup:
                    if failure is None:
                        failure = cleanup
                    else:
                        failure.add_note(f"stopping another runner also failed: {cleanup!r}")
        for runner in live:
            if runner.wired is not None and not runner.quiesced:
                runner.quiesced = True
                try:
                    runner.wired.quiesce()
                except BaseException as cleanup:
                    if failure is None:
                        failure = cleanup
                    else:
                        failure.add_note(f"quiescing another runner also failed: {cleanup!r}")
        if mark:
            for runner in live:
                if runner.started_up and (marked := runner.resume.on_shutdown()):
                    said.append(f"marked {marked} in-flight lease(s) for restart-resume")
        if failure is not None:
            raise failure
        return said

    def close_all(self) -> None:
        """Close every live runner's graph, then its wiring, attempting each, and refuse further opens. Later calls do
        nothing."""
        thread = threading.get_ident()
        with self._condition:
            while self._closing_all is not None and self._closing_all != thread:
                self._condition.wait()
            if self._closed or self._closing_all == thread:
                return
            self._closed = True
            self._closing_all = thread
            while any(owner != thread for owner in (*self._opening, *self._retiring)):
                self._condition.wait()
        failure: BaseException | None = None
        try:
            try:
                self.stop_all(mark=False)
            except BaseException as cleanup:
                failure = cleanup
            with self._lock:
                lives = self.live()
                children = tuple(self._children.values())
            closers: list[Callable[[], None]] = []
            for live in reversed(lives):
                closers.append(functools.partial(self.close_graph, live.runner, live.child))
                if live.wired is not None:
                    closers.append(live.wired.close)
            for child, runner in reversed(children):
                if not any(live.child is child for live in lives) and thread not in self._opening:
                    closers.append(functools.partial(self.close_graph, runner, child))
            for close in closers:
                try:
                    close()
                except BaseException as cleanup:
                    if failure is None:
                        failure = cleanup
                    else:
                        failure.add_note(f"closing another runner resource also failed: {cleanup!r}")
            for live in lives:
                self.remove(live.runner_id)
            with self._condition:
                while any(owner != thread for owner in self._closing_graphs.values()):
                    self._condition.wait()
        finally:
            with self._condition:
                self._closing_all = None
                self._condition.notify_all()
        if failure is not None:
            raise failure


def close_after(close: Callable[[], None], failure: BaseException) -> None:
    """Close what ``failure`` abandoned; a cleanup error is noted on it rather than raised over it."""
    try:
        close()
    except Exception as cleanup:
        failure.add_note(f"closing the runner after it also failed: {cleanup!r}")


class RunnerStartFailed(Exception):
    """A runner's start failed at ``step``; nothing of it is served."""

    def __init__(self, runner_id: str, step: RunnerStartStep, error: str) -> None:
        super().__init__(f"runner {runner_id}: {step}: {error}")
        self.runner_id = runner_id
        self.step: RunnerStartStep = step
        self.error = error


@contextlib.contextmanager
def _start_step(runner_id: str, step: RunnerStartStep) -> Generator[None, None, None]:
    try:
        yield
    except RunnerStartFailed:
        raise
    except Exception as exc:
        raise RunnerStartFailed(runner_id, step, str(exc) or type(exc).__name__) from exc


def run_startup_steps[W: IWiredRunner, R: IRunnerResume](live: LiveRunner[W, R], start: IRunnerStart[W, R]) -> None:
    """``live``'s per-runner startup steps, in the boot's order: the worker-shell refusal, the rejected-tracing
    announcement, its worker-scratch reconcile, then crash-orphan marking, takeover recovery and session reconcile —
    all before any of its passes or requests can begin. Raises :class:`RunnerStartFailed` naming the step."""
    runner, runner_id = live.runner, live.runner_id
    with _start_step(runner_id, "worker_shell"):
        if refusal := worker_shell_refusal(runner.config.worker_shell):
            raise ConfigError(f"runner {runner.config.name}: {refusal}")
    with _start_step(runner_id, "tracing"):
        announce_rejected_tracing(runner.trace_settings, runner.stores.outbound, runner.clock.now())
    with _start_step(runner_id, "worker_scratch"):
        start.reconcile_scratch(runner)
    with _start_step(runner_id, "resume"):
        if resumable := live.resume.on_startup():
            start.announce(
                StartupNote(
                    "marked crash-interrupted leases for restart-resume",
                    runner_id,
                    resumable,
                    f"marked {resumable} crash-interrupted lease(s) for restart-resume",
                )
            )
    live.started_up = True
    # After the marking, which skips a held lease; before any thread or request can begin an entry.
    with _start_step(runner_id, "takeovers"):
        if interrupted := live.resume.recover_takeovers():
            start.announce(
                StartupNote(
                    "ended crash-interrupted takeovers",
                    runner_id,
                    interrupted,
                    f"ended {interrupted} takeover(s) a crash interrupted mid-entry",
                )
            )
    # After the takeovers settle, and before any thread can dispatch a restart resume.
    with _start_step(runner_id, "sessions"):
        if stopped := live.resume.reconcile_sessions():
            start.announce(
                StartupNote(
                    "stopped turns a crash left running without a worker",
                    runner_id,
                    stopped,
                    f"stopped {stopped} turn(s) a crash left running without a worker",
                )
            )


def serve_runner[W: IWiredRunner, R: IRunnerResume](
    live: LiveRunner[W, R], runners: HostRunnerSet[W, R], start: IRunnerStart[W, R]
) -> None:
    """Serve a started ``live`` runner: wire its routes and stepper, register it, and start its drivers."""
    with _start_step(live.runner_id, "serve"):
        runners.serve(live, start)


@collaborator
@dataclass(frozen=True)
class StartingRunner[W: IWiredRunner, R: IRunnerResume]:
    """A runner composed, its startup steps run and placed among the host's runners, not yet served: the caller
    reports the host once between preparing a batch and running it, so a runner the hub released is told so before its
    first tick."""

    live: LiveRunner[W, R]
    runners: HostRunnerSet[W, R]
    start: IRunnerStart[W, R]

    @property
    def runner_id(self) -> str:
        return self.live.runner_id

    def run(self) -> None:
        """Serve the runner and start its drivers. Raises :class:`RunnerStartFailed`."""
        serve_runner(self.live, self.runners, self.start)


def start_runner[W: IWiredRunner, R: IRunnerResume](
    built: BuiltRunner, start: IRunnerStart[W, R], runners: HostRunnerSet[W, R]
) -> StartingRunner[W, R]:
    """Open ``built``'s child, which composes its runner, run its startup steps, and place it among the host's
    runners. Raises :class:`RunnerStartFailed` naming the step, with nothing of the runner left behind."""
    with runners.starting() as admitted:
        with _start_step(built.id, "compose"):
            if not admitted:
                raise RuntimeError(f"runner {built.id}: the host's runners are closed")
            runner, child = runners.open_composed(built)
        try:
            live = LiveRunner[W, R](runner, start.resume(runner), child=child)
            run_startup_steps(live, start)
            with _start_step(built.id, "serve"):
                runners.place(live)
        except BaseException as failure:
            close_after(functools.partial(runners.close_graph, runner, child), failure)
            raise
        return StartingRunner(live, runners, start)


def drain_runner[W: IWiredRunner, R: IRunnerResume](
    tokens: IWriteHubTokenRepository, runners: HostRunnerSet[W, R], start: IRunnerStart[W, R], runner_id: str
) -> bool:
    """Remove one retired runner, touching no other: withdraw its routes, stop its drivers, wait out its in-flight
    pass, mark and drain its workers, close its graph then its wiring, drop it from the host's runners, then delete its
    sealed token. Its identity and settings rows stay. Whether it was running."""
    with runners.retire_one(runner_id) as live:
        if live is None:
            return False
        start.withdraw(runner_id)
        if live.drivers is not None:
            live.drivers.stop()
        if live.wired is not None:
            live.wired.quiesce()
        with contextlib.ExitStack() as draining:
            # Unwound last-registered first: the shutdown marking, then the graph, wiring, removal and token.
            draining.callback(runners.remove, runner_id)
            draining.callback(tokens.drop, runner_id)
            if live.wired is not None:
                draining.callback(live.wired.close)
            draining.callback(runners.close_graph, live.runner, live.child)
            if live.started_up:
                live.resume.on_shutdown()
        get_logger("blizzard.runner.host").info("drained a retired runner", runner_id=runner_id)
        return True


@dataclass
class HostRunnerReconcile[W: IWiredRunner, R: IRunnerResume]:
    """The host tick's reconcile of its live runners against the store's hosted ones: it starts each active runner not
    running — retrying a failed start — and drains each retired runner still running; a retired runner's leftover
    sealed token is deleted. A runner that fails to start is held in ``failures`` and left unstarted, and its
    neighbours keep ticking."""

    roster: IReadHostedRunnerRepository
    tokens: IWriteHubTokenRepository
    tick_in_force: HostTickInForce[SubscriptionDeclaration]
    runners: HostRunnerSet[W, R]
    source: IHostedRunnerSource
    failures: RunnerStartFailures
    _start: IRunnerStart[W, R] | None = field(default=None, init=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def bind(self, start: IRunnerStart[W, R], runners: HostRunnerSet[W, R]) -> None:
        """Start and withdraw runners through ``start``, the serving app's, from now on; bound once. ``runners`` is
        that app's set, refused unless it is the one this reconcile drains."""
        if runners is not self.runners:
            raise RuntimeError("the runner reconcile drains another root's runner set than the app serves")
        if self._start is start:
            return
        if self._start is not None:
            raise RuntimeError("the runner reconcile is already bound to an app's start")
        self._start = start

    @property
    def start(self) -> IRunnerStart[W, R]:
        return self._bound_start()

    def _bound_start(self) -> IRunnerStart[W, R]:
        if self._start is None:
            raise RuntimeError("the runner reconcile is not bound to an app's start")
        return self._start

    def run(self) -> None:
        with self._lock:
            roster = self.roster.roster()
            retired = roster.retired
            plan = reconcile(roster.active, retired, self.runners.running(), self.failures.failed())
            for runner_id in plan.forget_failures:
                self.failures.clear(runner_id)
            for runner_id in plan.drain:
                drain_runner(self.tokens, self.runners, self.start, runner_id)
            # A retired runner not running — retired while the host was stopped, or halted — is withdrawn and its
            # leftover token dropped; only one still holding a token costs the tick a write.
            stale = retired - self.runners.running()
            for runner_id in sorted(stale & self.tokens.held_runner_ids()):
                with self.runners.unclaimed(runner_id) as unclaimed:
                    if not unclaimed:
                        continue
                    self.start.withdraw(runner_id)
                    self.tokens.drop(runner_id)
            for runner_id in sorted(stale & {runner.id for runner in self.runners.halted() if runner.id is not None}):
                with self.runners.unclaimed(runner_id) as unclaimed:
                    if not unclaimed:
                        continue
                    self.start.withdraw(runner_id)
                    self.runners.unhalt(runner_id)
            starting = [prepared for runner_id in plan.start if (prepared := self._prepare(runner_id)) is not None]
            if not starting:
                return
            # One report between preparing the batch and running it: a runner the hub released claims nothing.
            self.tick_in_force.current().report()
            for prepared in starting:
                try:
                    prepared.run()
                except RunnerStartFailed as exc:
                    try:
                        self.runners.abandon(prepared.runner_id, self.start)
                    except Exception:  # the start failure is the one held; its siblings still start
                        get_logger("blizzard.runner.host").exception(
                            "closing a runner that failed to start also failed", runner_id=prepared.runner_id
                        )
                    self._failed(prepared.runner_id, exc)
                else:
                    self.failures.clear(prepared.runner_id)
                    get_logger("blizzard.runner.host").info("started a hosted runner", runner_id=prepared.runner_id)

    def _prepare(self, runner_id: str) -> StartingRunner[W, R] | None:
        if self.runners.claimed(runner_id):
            return None
        try:
            with _start_step(runner_id, "seed"):
                built = self.source.built(runner_id)
                if isinstance(built, HaltedRunner):
                    raise RunnerStartFailed(runner_id, "seed", "; ".join(built.errors))
            return start_runner(built, self.start, self.runners)
        except RunnerStartFailed as exc:
            self._failed(runner_id, exc)
            return None

    def _failed(self, runner_id: str, exc: RunnerStartFailed) -> None:
        with self.runners.unclaimed(runner_id) as unclaimed:
            if not unclaimed:
                return
            self._hold_failure(runner_id, exc)

    def _hold_failure(self, runner_id: str, exc: RunnerStartFailed) -> None:
        failure = RunnerStartFailure(exc.step, exc.error)
        if self.failures.hold(runner_id, failure):
            get_logger("blizzard.runner.host").error(
                "a hosted runner failed to start", runner_id=runner_id, step=exc.step, detail=exc.error
            )
        name = next((runner.name for runner in self.runners.halted() if runner.id == runner_id), runner_id)
        halted = HaltedRunner(name, runner_id, (f"failed to start at {exc.step}: {exc.error}",))
        self.runners.halt(halted)
        self.start.halt(halted)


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
    extend: Callable[[LegacyRegistry], None] | None = None,
    extra_values: ScopeValues | None = None,
) -> HostProcess:
    """The host's own graph, with no runner on it yet. ``config`` carries the host's keys; its credential renewal
    covers ``subscriptions``. A host holding ``host_token``, its own credential, is registered and reports to its hub.
    ``host_config`` and ``settings_in_force`` are :func:`~blizzard.runner.host_root.open_host_infrastructure`'s.
    Flags are ``config``'s load resolution, else — for a config built in code — its registry's defaults under its
    overrides, each ignored override warned of here, once."""
    install_runner_guard()
    from blizzard.runner.host_root import open_host_infrastructure
    from blizzard.runner.hub.host_options import HostHubOptions
    from blizzard.runner.lifecycle.host_lane_drain import HostLaneDrain
    from blizzard.runner.tracing.host_options import HostTracingOptions
    from blizzard.runner.wiring import HostRuntimeOptions

    env = os.environ if environ is None else environ
    roster = HostRunnerRoster()
    tick_in_force = HostTickInForce(HostTick(), tuple(subscriptions))
    owner = open_host_infrastructure(
        config,
        clock,
        monotonic_clock,
        HostRuntimeOptions(env, events, tcp_socket),
        HostHubOptions(config.hub_url, host_token, roster.current),
        HostTracingOptions(
            config.tracing, env, declared_telemetry_names(), platform_tracing, received_telemetry, trace_platform
        ),
        tick_in_force=tick_in_force,
        roster=roster,
        host_config=host_config,
        settings_in_force=settings_in_force,
        store_hosts=store_hosts,
        extend=extend,
        extra_values=extra_values,
    )
    try:
        resolver = owner.resolver
        engine = resolver.get(Engine)
        platform_tracing = resolver.get(IPlatformTracing)
        received_telemetry = resolver.get(IReceivedTelemetryExport)
        readiness = resolver.get(ReadinessService)
        host_stores = resolver.get(HostStores)
        usage_http_client = resolver.get(LazyUsageHttpClient)
        bindings = resolver.get(ISubscriptionBindings)
        children = resolver.get(IChildProcesses)
        tool_profile = resolver.get(ToolProfileHolder)
        host_identity = resolver.get(HostIdentityHolder)
        host_registration = resolver.get(HostRegistrationHolder)
        host_hub = resolver.get(HttpHostHubClient | None)
        process = resolver.get(LinuxProcessProbe)
        host = HostProcess(
            engine=engine,
            readiness=readiness,
            host_stores=host_stores,
            listeners=resolver.get(Listeners),
            events=resolver.get(EventBroker | None),
            clock=clock,
            monotonic_clock=monotonic_clock,
            zone=resolver.get(tzinfo),
            process=process,
            children=children,
            invariants=resolver.get(HostInvariantCheck),
            hub_tokens=resolver.get(HubTokens),
            telemetry_receiver=resolver.get(TelemetryReceiver),
            tick_in_force=tick_in_force,
            runner_roster=roster,
            usage_http_client=usage_http_client,
            flag_registry=resolver.get(FlagRegistry),
            flags=resolver.get(Flags),
            platform_tracing=platform_tracing,
            received_telemetry=received_telemetry,
            host_identity=host_identity,
            host_registration=host_registration,
            host_hub=host_hub,
            tool_profile=tool_profile,
            retirements=resolver.get(RetirementNotices),
            infrastructure=owner,
        )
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
                    registration=host_registration,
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
    """What restores a runner whose token resolves to another runner than the one configured, or is refused."""
    return (
        f"set the token of runner {runner_id} with `blizzard runner token set --runner {config.name}`, "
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
    executor = SpawnerExecutor(max_workers=1, thread_name_prefix="blizzard-spawner")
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

    The store's readiness, read once as the runner's child opens, gates recovery of retained bindings on every
    assembly. A supplied ``selection`` overrides selection on the first assembly; ``bzh:pluggable-seams`` owns binding
    lifetime."""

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
        stores: RunnerChildStores,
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
        self._stores = stores.stores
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

    def assemble(self, key: HarnessAssemblyKey, current: HarnessSet | None, *, recovering: bool = False) -> HarnessSet:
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
        pending_recovery: set[str] = set()
        if not recovering and self._ready:
            active_ids = {
                lease.harness_id
                for lease in self._stores.lease_record.list_active_leases()
                if lease.session_id is not None and lease.harness_id is not None
            }
            recovery_ids: set[str] = set()
            families = harness_families()
            for section in sections:
                if section.enabled or section.harness_id not in active_ids:
                    continue
                family = families[section.harness_id]
                binary = probed_binary(family, section)
                if not versions.binary_present(binary):
                    continue
                if len(family) > 1:
                    raw = versions.observe_version(binary)
                    if not any(cast(IVersionSelectedDeclaration[Any], item).admits_version(raw) for item in family):
                        pending_recovery.add(section.harness_id)
                        self._binary_versions.forget(binary)
                        continue
                recovery_ids.add(section.harness_id)
            if recovery_ids:
                recovery_sections = tuple(
                    replace(cast(Any, section), enabled=True) if section.harness_id in recovery_ids else section
                    for section in sections
                )
                recovery_selection = select_harness_bindings(
                    HarnessSections(recovery_sections),
                    versions=versions,
                )
                chosen = BindingSelection(
                    {
                        harness_id: recovery_selection.of(harness_id) if harness_id in recovery_ids else declaration
                        for harness_id, declaration in chosen.chosen.items()
                    }
                )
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
            selftest_results=self._stores.selftest_results,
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
            selected_set = replace(selected_set, recovery=self.assemble(recovery_key, current, recovering=True))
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
    stores: RunnerChildStores,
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
        stores=stores,
    )


def open_runner_harness_sets(assembly: RunnerHarnessAssembly) -> Iterator[HarnessSets]:
    """A runner's harness sets, opened on their first set so a bad entry fails the child's opening; closing forgets
    the invocations each set retains."""
    sets = HarnessSets(assembly.assemble)
    sets.select(assembly.first_key())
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
    reader: RunnerSettingsReader | None, settings: IWriteRunnerSettings
) -> ISeedRunnerSettings | None:
    """The seed of a runner's settings record over its reader's entry; ``None`` unless that entry is authored."""
    if reader is None or reader.entry.authored is None:
        return None
    return reader.seeder(settings)


def runner_process(
    built: BuiltRunner,
    host: HostProcess,
    stores: RunnerChildStores,
    identity: RunnerIdentityHolder,
    identity_verdict: IdentityVerdictHolder,
    retirement: RetiredRunnerWatch,
    hub_token: HubTokenHolder,
    events: IRunnerEventPublisher | None,
    flags: FlagsHolder,
    hub_version: HubVersionHolder,
    harness_sets: HarnessSets,
    harness_key: RunnerHarnessKey,
    trace_settings: TracingSettings,
    trace_sweep: LeaseTraceSweep | None,
    trace_replay: LeaseTraceReplay,
    settings_reader: RunnerSettingsReader | None,
    settings_seed: ISeedRunnerSettings | None,
) -> RunnerProcess:
    """A runner child's runner, assembled from the collaborators its child registers."""
    return RunnerProcess(
        host=host,
        config=built.config,
        connections=stores.connections,
        stores=stores.stores,
        external_usage_attempts=stores.external_usage_attempts,
        harness_sets=harness_sets,
        trace_settings=trace_settings,
        trace_sweep=trace_sweep,
        trace_replay=trace_replay,
        identity=identity,
        identity_verdict=identity_verdict,
        retirement=retirement,
        hub_token=hub_token,
        events=events,
        flags=flags,
        hub_version=hub_version,
        settings_reader=settings_reader,
        settings_seed=settings_seed,
        harness_key=harness_key,
    )


@dataclass(frozen=True)
class RunnerApplyTarget:
    """One runner's settings record as a host settings document reaches it: its reader and its store."""

    reader: RunnerSettingsReader
    store: RunnerSettingsStore


def runner_apply_target(reader: RunnerSettingsReader | None, store: RunnerSettingsStore) -> RunnerApplyTarget | None:
    """``None`` for a runner with no settings reader, which no document reaches."""
    return RunnerApplyTarget(reader, store) if reader is not None else None


def build_host_settings_application(
    connections: RunnerStoreConnections,
    settings: HostSettingsStore,
    workspaces: HostWorkspaceStore,
    subscriptions: HostSubscriptionStore,
    served: ServedRunners,
    reader: HostSettingsReader,
    clock: IClock,
    drivers: IWakeDrivers,
) -> HostSettingsApplication:
    """The host settings document's apply and export: the host's record and host-scoped records, and the record of
    each runner served when the apply runs, each over that runner's own connections. Judged through ``reader`` and
    each runner's file entry."""

    def targets() -> dict[str, RunnerApplyTarget]:
        # The optional role is a type form, which ``each``'s ``type[T]`` does not admit.
        role = cast("type[RunnerApplyTarget | None]", RunnerApplyTarget | None)
        return {runner_id: target for runner_id, target in served.each(role) if target is not None}

    def entries() -> dict[str, RunnerEntry]:
        return {runner_id: target.reader.entry for runner_id, target in targets().items()}

    unit = HostSettingsApplyStore(
        connections,
        settings=settings,
        workspaces=workspaces,
        subscriptions=subscriptions,
        runners=lambda: {runner_id: target.store for runner_id, target in targets().items()},
    )
    return HostSettingsApplication(unit, HostApplyJudge(reader, entries), HOST_REGISTRY, clock, drivers=drivers)


def build_settings_stores(
    engine: Engine, *, errors: RunnerStoreErrorFactory, runner_id: str
) -> tuple[IRunnerIdentityStore, IWriteRunnerSettings]:
    """Construct the runner-bound identity and settings adapters for the CLI edge."""
    return settings_adapters(RunnerStoreConnections(engine, errors, runner_id), SystemClock())


def build_host_settings_store(engine: Engine, *, errors: RunnerStoreErrorFactory) -> IWriteHostSettings:
    """Construct the host's settings adapter for the CLI edge — the seed at a host's start."""
    return _build_host_stores(RunnerStoreConnections(engine, errors), SystemClock()).settings


def build_stores(engine: Engine, *, errors: RunnerStoreErrorFactory, runner_id: str | None) -> RunnerStores:
    """Construct and wire every extracted concept-store adapter over a migrated engine, bound to ``runner_id`` (or
    unbound, ``None``)."""
    return runner_store_bundle(RunnerStoreConnections(engine, errors, runner_id), SystemClock())


def build_runner_admission(
    engine: Engine, *, errors: RunnerStoreErrorFactory, runner_id: str, clock: IClock
) -> IRunnerAdmission:
    """The admission of ``runner_id`` into the store ``engine`` opens: its runner half bound to it, its host half naming
    it, the store's identity rows read through the runner audit for a store that hosts no runner yet."""
    return runner_admission_store(RunnerStoreConnections(engine, errors, runner_id), clock)


@contextlib.contextmanager
def runner_admission(db_url: str, *, runner_id: str, clock: IClock) -> Generator[IRunnerAdmission, None, None]:
    """:func:`build_runner_admission` over its own engine, for ``runner init``'s join on a stopped host; disposes the
    engine on exit."""
    engine = create_engine_from_url(db_url)
    try:
        yield build_runner_admission(
            engine,
            errors=RunnerStoreErrorFactory(get_logger("blizzard.runner.store")),
            runner_id=runner_id,
            clock=clock,
        )
    finally:
        engine.dispose()


@collaborator
@dataclass(frozen=True)
class _RunnerAdmissions:
    admit: Callable[[str], IRunnerAdmission]

    def admission(self, runner_id: str) -> IRunnerAdmission:
        return self.admit(runner_id)


def _recorded_name(recorded: Mapping[str, RecordedName], runner_id: str) -> str:
    """:func:`hosted_name` of what ``recorded`` holds of ``runner_id``."""
    name = recorded.get(runner_id, RecordedName())
    return hosted_name(name.stored, name.identity_name, runner_id)


@dataclass(frozen=True)
class _HostedRunnerNames:
    """A hosted runner's ``[[runner]]`` name, else its stored one, read for every runner at once."""

    host: HostConfig
    audit: IRunnerAudit

    def names_of(self, runner_ids: Sequence[str]) -> Mapping[str, str]:
        declared = {entry.id: entry.name for entry in self.host.runners if entry.id is not None}
        recorded = self.audit.recorded_names() if any(runner_id not in declared for runner_id in runner_ids) else {}
        return {runner_id: declared.get(runner_id) or _recorded_name(recorded, runner_id) for runner_id in runner_ids}

    def declared_names(self) -> frozenset[str]:
        return frozenset(entry.name for entry in self.host.runners)


@collaborator
@dataclass(frozen=True)
class _NewRunnerSettings:
    """A new runner's entries judged as a store-only runner's are, over the host as ``host`` reads it at the add —
    its workspaces and subscriptions as their records state them — before its hub mints its id."""

    host: Callable[[], HostConfig]

    def problems(self, name: str, entries: Mapping[str, Entry]) -> Mapping[str, str]:
        host = self.host()
        try:
            entry = host.hosted_entry(None, name)
        except (ConfigError, ValueError) as exc:
            return {"name": str(exc)}
        return RunnerEntriesJudge(host, entry).validate(entries)


@collaborator
@dataclass(frozen=True)
class _SealingTokens:
    """Seals each added runner's token under the host's key, minting its first generation when it holds none."""

    tokens: Callable[[], HubTokens]

    def seal_first(self, runner_id: str, token: str) -> SealedValue:
        return self.tokens().seal_first(runner_id, token)


def host_settings_reader(host: HostConfig, stores: HostStores | HostReadStores) -> HostSettingsReader:
    """The reader of ``host``'s stored entries and records over ``stores``."""
    return HostSettingsReader(host, stores.settings, stores.pass_snapshot)


def _file_records(config: HostConfig, stores: HostStores | HostReadStores) -> tuple[HostRecord, ...]:
    """Each ``[[workspace]]`` and ``[[subscription]]`` table as the record a seed makes of it, whole from its table,
    the first of a key only. A deprecated ``workspace_prompt`` override for a workspace is its ``prompt``, with
    ``prompt_file`` and ``prompt_package`` at their defaults, since the override already won over every file
    prompt."""
    authored = config.authored
    if authored is None:
        return ()
    records: dict[tuple[RecordKind, str], HostRecord] = {}
    for kind in (RecordKind.WORKSPACE, RecordKind.SUBSCRIPTION):
        tables = cast(object, authored.get(str(kind), []))
        for table in cast(list[object], tables) if isinstance(tables, list) else []:
            if not isinstance(table, dict):
                continue
            entry = cast(dict[str, object], table)
            if not isinstance(key := entry.get(key_name(kind)), str) or (kind, key.strip()) in records:
                continue
            settings = {name: value for name, value in entry.items() if name != key_name(kind)}
            if kind is RecordKind.WORKSPACE:
                override = stores.workspace_prompt.workspace_prompt_override(key.strip())
                if override is not None:
                    settings = PromptChange.stating("prompt", override).applied_to(settings)
            records[kind, key.strip()] = HostRecord(kind, key.strip(), 0, settings)
    return tuple(records.values())


def seed_record_tables(config: HostConfig, stores: HostStores, *, clock: IClock) -> None:
    """Seed steps 2-3: each ``[[workspace]]`` and ``[[subscription]]`` table with no record becomes one
    (:func:`_file_records`), each its own write under the seed's door and actor; a record the store holds, retired
    or not, is never touched."""
    services = build_host_record_services(
        host_settings_reader(config, stores), stores.workspaces, stores.subscriptions, clock
    )
    for record in _file_records(config, stores):
        services[record.kind].seed(record.key, record.settings)


def seeded_records(config: HostConfig, stores: HostStores | HostReadStores) -> HostRecordsSnapshot:
    """The host's records as they stand once its file's tables are seeded (:func:`seed_record_tables`), read with no
    write: for a verb that judges against them and must leave the store as it found it when it refuses."""
    workspaces = stores.workspaces.records(retired=True)
    subscriptions = stores.subscriptions.records()
    held = {(record.kind, record.key) for record in workspaces} | {
        (RecordKind.SUBSCRIPTION, record.key) for record in stores.subscriptions.records(retired=True)
    }
    unseeded = [record for record in _file_records(config, stores) if (record.kind, record.key) not in held]

    def ordered(records: Sequence[HostRecord]) -> tuple[HostRecord, ...]:
        return tuple(sorted(records, key=lambda record: record.key))

    return HostRecordsSnapshot(
        workspaces=ordered(
            [r for r in workspaces if not r.retired] + [r for r in unseeded if r.kind is RecordKind.WORKSPACE]
        ),
        subscriptions=ordered([*subscriptions, *(r for r in unseeded if r.kind is RecordKind.SUBSCRIPTION)]),
        retired_workspaces=tuple(r for r in workspaces if r.retired),
    )


def held_records(config: HostConfig, stores: HostStores | HostReadStores, kind: RecordKind) -> tuple[HostRecord, ...]:
    """Every record of ``kind`` the host holds, retired ones included, once its file's tables are seeded — each one
    the store holds none of at the revision its seed writes — read with no write, so a stopped host's reads show what
    its next start serves."""
    held = stores.records_of(kind).records(retired=True)
    keys = {record.key for record in held}
    unseeded = [
        replace(record, revision=1)
        for record in _file_records(config, stores)
        if record.kind is kind and record.key not in keys
    ]
    return tuple(sorted((*held, *unseeded), key=lambda record: record.key))


def recorded_host_config(
    config: HostConfig, stores: HostStores | HostReadStores, records: HostRecordsSnapshot | None = None
) -> HostConfig:
    """``config`` with its workspaces and subscriptions the store's active records — or ``records`` — over its stored
    entries; raises :class:`ValueError` when they do not resolve."""
    reader = HostSettingsReader(config, stores.settings, stores.pass_snapshot)
    if records is None:
        return reader.current()
    held = stores.settings.snapshot()
    return reader.resolve(HostSettingsSnapshot(held.revision, held.entries, records))


def build_hosted_runner_service(
    host: HostConfig,
    engine: Engine,
    hub: IHostRunnerHub,
    *,
    clock: IClock,
    environ: Mapping[str, str] | None = None,
) -> HostedRunnerService:
    """The service that adds and retires a stopped host's runners in the store ``engine`` opens, under the host's
    token through ``hub``, over host stores and a token sealer of its own; a new runner is judged against ``host``,
    resolved from the store's records."""
    stores = build_host_stores(engine, errors=RunnerStoreErrorFactory(get_logger("blizzard.runner.store")), clock=clock)
    sealer = functools.partial(
        _sealing_hub_tokens,
        stores.hub_tokens,
        host.root,
        environ=os.environ if environ is None else environ,
        clock=clock,
    )
    return _hosted_runner_service(host, engine, hub, stores, sealer, clock, judged=lambda: host)


def running_host_runner_service(
    host_config: HostConfig,
    engine: Engine,
    stores: HostStores,
    tokens: HubTokens,
    clock: IClock,
    in_force: HostSettingsInForce | None,
    hub: IHostRunnerHub,
) -> HostedRunnerService:
    """The service that adds and retires a running host's runners, under the host's token through ``hub``, over
    the host's own stores and sealed tokens. A host holding settings in force judges a new runner by its reader; any
    other by ``host_config``."""
    return _hosted_runner_service(
        host_config,
        engine,
        hub,
        stores,
        tokens.ready_to_seal,
        clock,
        judged=in_force.reader.current if in_force is not None else lambda: host_config,
    )


def _hosted_runner_service(
    host: HostConfig,
    engine: Engine,
    hub: IHostRunnerHub,
    stores: HostStores,
    tokens: Callable[[], HubTokens],
    clock: IClock,
    *,
    judged: Callable[[], HostConfig],
) -> HostedRunnerService:
    errors = RunnerStoreErrorFactory(get_logger("blizzard.runner.store"))
    return HostedRunnerService(
        hosted=stores.hosted_runners,
        admissions=_RunnerAdmissions(functools.partial(_admission_of, engine, errors=errors, clock=clock)),
        settings=_NewRunnerSettings(judged),
        names=_HostedRunnerNames(host, stores.runner_audit),
        tokens=_SealingTokens(tokens),
        hub=hub,
        clock=clock,
    )


def _admission_of(
    engine: Engine, runner_id: str, *, errors: RunnerStoreErrorFactory, clock: IClock
) -> IRunnerAdmission:
    return build_runner_admission(engine, errors=errors, runner_id=runner_id, clock=clock)


def build_read_stores(engine: Engine, *, errors: RunnerStoreErrorFactory, runner_id: str | None) -> RunnerReadStores:
    """The read-only bundle a controller-facing collaborator takes — narrows build_stores's
    bundle over the same adapter instances, never a second one — bound to the configured ``runner_id``, or unbound
    (reading as empty) for a runner that has none yet."""
    return RunnerReadStores.of(build_stores(engine, errors=errors, runner_id=runner_id))


def build_host_read_stores(engine: Engine, *, errors: RunnerStoreErrorFactory) -> HostReadStores:
    """The read-only host-store bundle a short-lived CLI verb takes."""
    return HostReadStores.of(build_host_stores(engine, errors=errors, clock=SystemClock()))


def build_runner_transfer(
    source: Engine, destination: Engine, *, errors: RunnerStoreErrorFactory, runner_id: str, clock: IClock
) -> IRunnerTransfer:
    """The copy of ``runner_id`` from the migrated ``source`` store into ``destination``: both stores' connections bound
    to it, and the destination's host member running the host half on the copy's transaction."""
    return runner_transfer_store(
        RunnerStoreConnections(source, errors, runner_id),
        RunnerStoreConnections(destination, errors, runner_id),
        clock,
    )


def build_runner_removal(engine: Engine, *, errors: RunnerStoreErrorFactory, runner_id: str) -> IRunnerRowRemoval:
    """The removal of ``runner_id``'s rows from the store ``engine`` opens, its connections bound to it."""
    return runner_row_removal_store(RunnerStoreConnections(engine, errors, runner_id))


@dataclass(frozen=True)
class RunnerStoreFiles:
    """The offline verbs' reach into store files by URL — each call opens its engines and disposes of them before it
    returns, so a verb holds no store open between its steps."""

    errors: RunnerStoreErrorFactory
    clock: IClock

    def reads_for(self, runner_id: str) -> RunnerBoundStoreFiles:
        return RunnerBoundStoreFiles(self, runner_id)

    def for_runner(self, runner_id: str) -> RunnerBoundStoreFiles:
        return RunnerBoundStoreFiles(self, runner_id)

    def named_runners(self, url: str) -> tuple[str, ...]:
        with _engine(url) as engine:
            return build_host_stores(engine, errors=self.errors, clock=self.clock).runner_audit.named_runners()

    def host_roster(self, url: str) -> HostRoster:
        """The store at ``url``'s runners, read once: its identity rows, hosted runners and their stored names."""
        with _engine(url) as engine:
            stores = build_host_stores(engine, errors=self.errors, clock=self.clock)
            hosted = stores.hosted_runners
            recorded = stores.runner_audit.recorded_names()
            return HostRoster(
                named=stores.runner_audit.named_runners(),
                hosted=hosted.hosted_runner_ids(),
                split=hosted.roster(),
                names={runner_id: _recorded_name(recorded, runner_id) for runner_id in recorded},
                beside_the_file=beside_the_file_of(hosted.all_hosted()),
            )

    def host_identity(self, url: str) -> HostIdentity | None:
        with _engine(url) as engine:
            return build_host_read_stores(engine, errors=self.errors).host_identity.host_identity()

    def sealed_key_ids(self, url: str) -> frozenset[str]:
        with _engine(url) as engine:
            return build_host_read_stores(engine, errors=self.errors).hub_tokens.key_ids()

    def held_bindings(self, url: str) -> tuple[HeldBinding, ...]:
        with _engine(url) as engine:
            named = build_host_stores(engine, errors=self.errors, clock=self.clock).runner_audit.named_runners()
            return tuple(
                HeldBinding(runner_id, binding)
                for runner_id in named
                for binding in build_read_stores(
                    engine, errors=self.errors, runner_id=runner_id
                ).environments.held_bindings()
            )


@dataclass(frozen=True)
class RunnerBoundStoreFiles:
    """:class:`RunnerStoreFiles` bound to one runner."""

    files: RunnerStoreFiles
    runner_id: str

    def copy_runner(
        self,
        source_url: str,
        destination_url: str,
        *,
        workspace_ids: Mapping[str, str] | None = None,
        bound_workspaces: Sequence[str] = (),
        ingest: HostIngest | None = None,
        hub_token: SealedValue | None = None,
    ) -> None:
        with _engine(source_url) as source, _engine(destination_url) as destination:
            build_runner_transfer(
                source, destination, errors=self.files.errors, runner_id=self.runner_id, clock=self.files.clock
            ).copy_runner(
                workspace_ids=workspace_ids, bound_workspaces=bound_workspaces, ingest=ingest, hub_token=hub_token
            )

    def remove_runner_rows(self, url: str, *, keep_counters: bool, drop_host: bool = False) -> None:
        with _engine(url) as engine:
            build_runner_removal(engine, errors=self.files.errors, runner_id=self.runner_id).remove_runner_rows(
                keep_counters=keep_counters, drop_host=drop_host
            )

    def runner_view(self, url: str) -> RunnerStoreView:
        errors, clock = self.files.errors, self.files.clock
        with _engine(url) as engine:
            runner = build_read_stores(engine, errors=errors, runner_id=self.runner_id)
            host = build_host_stores(engine, errors=errors, clock=clock)
            identity = runner.identity.runner_identity()
            return RunnerStoreView(
                named_runners=host.runner_audit.named_runners(),
                tenant_id=identity.tenant_id if identity is not None else None,
                open_elicitation_lease_ids=frozenset(runner.elicitations.in_flight_elicitation_lease_ids()),
                open_takeover_chunk_ids=frozenset(runner.takeover.open_takeover_chunk_ids()),
                held_bindings=tuple(runner.environments.held_bindings()),
                last_alive_at=host.daemon_liveness.last_daemon_liveness(),
                served_projects=_served_slugs(runner.served_projects.served_projects_answer()),
            )

    def latest_host_ingest(self, url: str) -> HostIngest | None:
        with _engine(url) as engine:
            return build_host_read_stores(engine, errors=self.files.errors).host_ingests.latest_host_ingest(
                self.runner_id
            )

    def sealed_hub_token(self, url: str) -> SealedHubToken | None:
        with _engine(url) as engine:
            return build_host_read_stores(engine, errors=self.files.errors).hub_tokens.sealed(self.runner_id)


def _served_slugs(answer: ServedProjectsAnswer | None) -> tuple[str, ...]:
    if answer is None:
        return ()
    return tuple(p.slug or p.entry for p in answer.projects if p.resolved())


def build_runner_store_files(clock: IClock | None = None) -> RunnerStoreFiles:
    """The store-file seams an offline verb moves a runner's rows through."""
    return RunnerStoreFiles(RunnerStoreErrorFactory(get_logger("blizzard.runner.store")), clock or SystemClock())


@contextlib.contextmanager
def _engine(url: str) -> Generator[Engine, None, None]:
    engine = create_engine_from_url(url)
    try:
        yield engine
    finally:
        engine.dispose()


_runner_bound_stores_conforms: type[IRunnerBoundStores] = RunnerBoundStoreFiles


_ingest_stores_conforms: type[IIngestStores] = RunnerStoreFiles


@collaborator
@dataclass(frozen=True)
class DotenvTokenFiles:
    """Runner tokens in host directories' ``.env`` files."""

    def held(self, root: Path, token_env: str) -> str:
        return HubTokenFile.of(root, token_env).held()

    def remove(self, root: Path, token_env: str) -> None:
        HubTokenFile.of(root, token_env).remove()


_token_files_conforms: type[ITokenFiles] = DotenvTokenFiles


@collaborator
@dataclass(frozen=True)
class HostKeyCiphers:
    """The ciphers under a host directory's key: read from ``environ`` first and its ``data/secret-keys/``
    otherwise, as its service resolves it; a source's own directory key comes before ``environ``'s."""

    environ: Mapping[str, str]

    def cipher(self, root: Path) -> ISecretCipher | None:
        keys = host_key_provider(self.environ, HostLayout(root), mint=False)
        return None if keys is None else secret_cipher(keys)

    def sealing_cipher(self, root: Path, *, sealed_under: frozenset[str]) -> ISecretCipher:
        return secret_cipher(sealing_key_provider(self.environ, HostLayout(root), sealed_under=sealed_under))

    def source_ciphers(self, root: Path) -> tuple[ISecretCipher, ...]:
        layers = (
            host_key_provider({}, HostLayout(root), mint=False),
            host_key_provider(self.environ, HostLayout(root), mint=False)
            if self.environ.get(ENV_HOST_SECRET_KEY)
            else None,
        )
        return tuple(secret_cipher(keys) for keys in layers if keys is not None)


_host_ciphers_conforms: type[IHostCiphers] = HostKeyCiphers


def declared_workspace(workspace: HostWorkspace, host_root: Path) -> DeclaredWorkspace:
    """``workspace`` as the transfer declaration of it, its root resolved against ``host_root``, the host that declared
    it."""
    return DeclaredWorkspace(
        id=workspace.id,
        root=workspace.root,
        provider=workspace.provider,
        envs=workspace.envs,
        max_environments=workspace.max_environments,
        repos=workspace.repos,
        base_branch=workspace.base_branch,
        prompt=workspace.prompt,
        prompt_file=workspace.prompt_file,
        prompt_package=workspace.prompt_package,
        effective_root=workspace.settings(host_root).effective_workspace_root,
    )


def declared_subscription(subscription: SubscriptionDeclaration) -> DeclaredSubscription:
    return DeclaredSubscription(
        slug=subscription.slug,
        name=subscription.name,
        provider=subscription.provider,
        credentials_path=subscription.credentials_path,
        sample_interval_seconds=subscription.sample_interval_seconds,
        usage_api_base=subscription.usage_api_base,
    )


def host_declarations(config: HostConfig) -> HostDeclarations:
    """What ``config``'s host file declares, as transfer values: the one mapping a host's declarations take, for this
    host and for a source alike."""
    return HostDeclarations(
        root=config.root,
        config_path=config.config_path,
        runners=tuple(
            RunnerDeclaration(
                name=entry.name,
                id=entry.id,
                subscription=entry.subscription,
                bindings=tuple(DeclaredBinding(b.project, b.workspace) for b in entry.bindings),
                errors=entry.errors,
            )
            for entry in config.runners
        ),
        workspaces=tuple(declared_workspace(workspace, config.root) for workspace in config.workspaces),
        subscriptions=tuple(declared_subscription(subscription) for subscription in config.subscriptions),
    )


def ingest_host(config: HostConfig) -> IngestHost:
    """The host ``config`` loads, as the host an ingest runs into."""
    return IngestHost(
        root=config.root,
        data_dir=config.layout.data_dir,
        runners_dir=config.layout.runners_dir,
        db_url=config.db_url,
        hub_url=config.hub_url,
        holds_host_token=bool(config.host_token.value),
        declared=host_declarations(config),
    )


@domain_model
@dataclass(frozen=True)
class _OpenSource:
    """A source's loaded host, and the text of its host file when that is not on disk."""

    config: HostConfig
    host_text: str | None = None


@collaborator
@dataclass(frozen=True)
class ConfigSourceHosts:
    """Source hosts read through the host loader, for the host ``host``. A source it has opened is kept by path, so the
    runner it resolves and the ``[[runner]]`` it carries are the ones its loaded configuration names."""

    host: HostConfig
    _opened: dict[Path, _OpenSource] = field(default_factory=dict[Path, _OpenSource])

    def kind(self, source: Path) -> SourceKind:
        directory = None
        is_file = False
        header = b""
        if source.is_dir():
            directory = DirectoryState(HostLayout(source).graduation().value)
        elif source.is_file():
            is_file = True
            with source.open("rb") as handle:
                header = handle.read(len(SQLITE_HEADER))
        return classify_source(
            str(source), directory=directory, is_file=is_file, header=header, host_config_filename=HOST_CONFIG_FILENAME
        )

    def legacy_socket(self, root: Path) -> Path:
        return HostLayout(root).legacy_socket_path

    def open_host(self, path: Path) -> SourceHost:
        try:
            config = HostConfig.load(path, flag_registry=self.host.flag_registry, strict=self.host.strict)
            store = sqlite_store_file(config.db_url)
        except (ConfigError, StoreResetRefused) as exc:
            raise SourceUnsupported(f"cannot read the source host at {path}: {exc}") from exc
        self._opened[path] = _OpenSource(config)
        return SourceHost(SourceKind.HOST_DIRECTORY, path, store, host_declarations(config))

    def legacy_store(self, path: Path) -> tuple[Path, str]:
        layout = HostLayout(path)
        store = layout.legacy_store_path
        try:
            legacy = read_legacy_document(layout)
        except ConfigError as exc:
            raise SourceUnsupported(str(exc)) from exc
        named = legacy.get("db_url")
        if named is not None and sqlite_url(store) != named and f"sqlite:///{store}" != named:
            raise SourceUnsupported(
                f"{layout.legacy_config_path} names its store at {named}, not {store}: graduation reads the "
                f"directory's own store only, so graduate it by hand ({GRADUATION_PROCEDURE})"
            )
        return store, str(legacy.get("token_env", UNSUFFIXED_TOKEN_VARIABLE))

    def graduate(self, path: Path, *, runner_id: str, served: tuple[str, ...]) -> SourceHost:
        layout = HostLayout(path)
        store, token_env = self.legacy_store(path)
        try:
            config = HostConfig.graduated(
                path,
                read_legacy_document(layout),
                runner_id=runner_id,
                served=served,
                flag_registry=self.host.flag_registry,
                strict=self.host.strict,
            )
        except ConfigError as exc:
            raise SourceUnsupported(f"cannot graduate the runner file {layout.legacy_config_path}: {exc}") from exc
        self._opened[path] = _OpenSource(config, config.to_toml())
        return SourceHost(SourceKind.UNGRADUATED, path, store, host_declarations(config), token_env=token_env)

    def runner(self, source: SourceHost | None, name: str) -> RunnerDeclaration:
        config = self.host if source is None else self._open(source).config
        entry = config.sole_runner(name)
        return next(declared for declared in host_declarations(config).runners if declared.name == entry.name)

    def path_keys(self, source: SourceHost, runner: str) -> Mapping[tuple[str, ...], Path]:
        opened = self._open(source)
        table = self._table(opened, runner)
        found: dict[tuple[str, ...], Path] = {}
        for path_key in RUNNER_PATH_KEYS:
            value = runner_value(table, path_key.key, strict=self.host.strict)
            if isinstance(value, str) and value:
                located = Path(value).expanduser()
                found[path_key.key] = (located if located.is_absolute() else opened.config.root / located).resolve()
        return found

    def carried(
        self,
        source: SourceHost,
        runner: str,
        *,
        projects: tuple[DeclaredBinding, ...] | None,
        copies: Mapping[tuple[str, ...], Path],
    ) -> str:
        table = self._table(self._open(source), runner)
        values: dict[tuple[str, ...], str] = {}
        if projects is not None:
            values[("projects",)] = bindings_literal(tuple(ProjectBinding(b.project, b.workspace) for b in projects))
        for key, copied in copies.items():
            values[key] = string_literal(str(copied))
        try:
            return with_runner_values(table, values, strict=self.host.strict)
        except ConfigError as exc:
            raise SourceUnsupported(f"runner {runner}'s [[runner]] cannot be carried: {exc}") from exc

    def _open(self, source: SourceHost) -> _OpenSource:
        try:
            return self._opened[source.path]
        except KeyError:
            raise LookupError(
                f"{source.path} was not opened by this port; open it with open_host or graduate"
            ) from None

    def _table(self, opened: _OpenSource, runner: str) -> str:
        try:
            return runner_table(opened.config.layout, runner, strict=self.host.strict, text=opened.host_text)
        except ConfigError as exc:
            raise SourceUnsupported(str(exc)) from exc


_source_hosts_conforms: type[ISourceHosts] = ConfigSourceHosts


@collaborator
@dataclass(frozen=True)
class SeededHereRecords:
    """This host's workspaces and subscriptions from its store, as they stand once its file's tables are seeded."""

    host: HostConfig

    def held(self) -> HeldRecords:
        engine = create_engine_from_url(self.host.db_url)
        try:
            stores = build_host_read_stores(engine, errors=RunnerStoreErrorFactory(get_logger("blizzard.runner.store")))
            records = seeded_records(self.host, stores)
            try:
                recorded = recorded_host_config(self.host, stores, records)
            except ValueError as exc:
                raise ConfigError(str(exc)) from exc
        finally:
            engine.dispose()
        return HeldRecords(
            workspaces=tuple(declared_workspace(workspace, recorded.root) for workspace in recorded.workspaces),
            subscriptions=tuple(declared_subscription(subscription) for subscription in recorded.subscriptions),
            retired_workspace_ids=frozenset(record.key for record in records.retired_workspaces),
        )


_here_records_conforms: type[IHereRecords] = SeededHereRecords


def build_runner_ingest(
    host: HostConfig,
    hub: IHostHubClient,
    *,
    holder: Callable[[Path], str | None],
    clock: IClock | None = None,
    migrations: Callable[[str], MigrationRunner] = runner_store_migrations,
    files: IHostFiles | None = None,
    environ: Mapping[str, str] | None = None,
) -> RunnerIngest:
    """The ingest into the host ``host``, reaching its hub through ``hub``, probing sockets with ``holder``,
    migrating each source copy through ``migrations``, and reading each host's key from ``environ`` — the process
    environment by default — before its key directory."""
    resolved = clock or SystemClock()
    return RunnerIngest(
        host=ingest_host(host),
        sources=ConfigSourceHosts(host),
        stores=build_runner_store_files(resolved),
        host_file=HostFileEditor(strict=host.strict),
        tokens=DotenvTokenFiles(),
        ciphers=HostKeyCiphers(os.environ if environ is None else environ),
        hub=hub,
        holder=holder,
        files=files
        or HostFiles(
            locate_store=sqlite_store_file,
            not_a_store_file=StoreResetRefused,
            url_of=sqlite_url,
            set_aside_store=set_aside_sqlite,
            layout_of=HostLayout,
            hold_host=hold_host,
        ),
        clock=resolved,
        migrations=migrations,
        records=SeededHereRecords(host),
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

    def each[T](self, service: type[T]) -> Iterator[tuple[str, T]]:
        for served, resolved in _each_served(self._registry.current(), service):
            yield served.runner_id, resolved

    def views(self) -> ServedRunnerViews:
        current = self._registry.current()
        served = tuple(
            (ServedRunnerName(each.runner_id, each.name), view)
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


def served_runner_registry(host: HostProcess) -> HostRunnerRegistry:
    """The app's live runner registry, holding the host's halted runners until each served one is placed."""
    return HostRunnerRegistry(RunnerRegistry((), tuple(host.halted)))


def borrowed_runner_registry(borrowed: BorrowedRunners) -> HostRunnerRegistry:
    return borrowed.runners


def host_sign_in(
    registration: ICurrentHostRegistration, host_identity: ICurrentHostIdentity, runners: HostRunnerRegistry
) -> ISignInClient | None:
    """A registered host signs in as itself; an unregistered one as its first served runner."""
    if registration.current().registered():
        return HostSignInClient(registration, host_identity)
    return RunnerSignInClient(FirstServedIdentity(runners))


def borrowed_sign_in(
    registration: ICurrentHostRegistration | None,
    host_identity: ICurrentHostIdentity | None,
    identity: ICurrentRunnerIdentity | None,
) -> ISignInClient | None:
    """:func:`host_sign_in` over what an app built without a host root is handed; none without either."""
    if registration is not None and host_identity is not None and registration.current().registered():
        return HostSignInClient(registration, host_identity)
    if identity is not None:
        return RunnerSignInClient(identity)
    return None


def borrowed_runner_usage(borrowed: BorrowedRunner) -> IReadUsageRepository:
    """The usage reads of the stores a host-free runner child is lent; absent as the runner store without them."""
    if borrowed.stores is None:
        raise ServiceAbsent(RUNNER_STORE)
    return borrowed.stores.usage


def borrowed_runner_binding(borrowed: BorrowedRunner) -> IRunnerBinding | None:
    return borrowed.binding


def borrowed_runner_settings_reader(borrowed: BorrowedRunner) -> RunnerSettingsReader | None:
    return borrowed.settings_reader


def borrowed_runner_settings_authoring(borrowed: BorrowedRunner) -> RunnerSettingsAuthoring | None:
    return borrowed.settings_authoring


def federation_settings(config: RunnerConfig, sign_in: ISignInClient | None) -> FederationSettings | None:
    if sign_in is None:
        return None
    return FederationSettings(
        public_origins=config.public_origins,
        hub_url=config.hub_url,
        client=sign_in,
        role_policy=config.role_policy,
    )


def app_hub_auth_mode(client: AppHubClient) -> IHubAuthMode:
    return HttpHubAuthMode(client.client)


def app_jwks_cache(client: AppHubClient) -> IJwksCache:
    return JwksCache(client.client, "/api/auth/jwks.json")


def app_trusted_proxies(config: RunnerConfig) -> TrustedProxies:
    """The reverse-proxy trust set, empty by default — so ``X-Forwarded-Proto`` is ignored from every peer."""
    return TrustedProxies.parse(config.trusted_proxies)


def app_hub_origin(config: RunnerConfig) -> HubOrigin:
    """The one cross-origin caller ``GET /api/health`` admits."""
    return HubOrigin.of(config.hub_url)


def app_session_secret(config: RunnerConfig) -> SessionSecret:
    """The configured secret keeps sessions alive across a restart; without one, a fresh per-process secret means a
    restart invalidates every live session."""
    if config.session_secret:
        return SessionSecret(config.session_secret)
    get_logger("blizzard.runner").warning(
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


def runner_current_hub_token(token: HubTokenHolder) -> ICurrentHubToken:
    return token


def served_hub_proxy_client(client: HubProxyClient) -> HubProxyClient | None:
    return client


def borrowed_runner_config(borrowed: BorrowedRunner) -> ServedRunnerConfig:
    """The config a host-free runner child is lent; absent as the runner store without one."""
    if borrowed.config is None:
        raise ServiceAbsent(RUNNER_STORE)
    return ServedRunnerConfig(borrowed.config)


def borrowed_maybe_runner_config(borrowed: BorrowedRunner) -> ServedRunnerConfig | None:
    return ServedRunnerConfig(borrowed.config) if borrowed.config is not None else None


def borrowed_hub_proxy_client(borrowed: BorrowedRunner) -> HubProxyClient | None:
    return HubProxyClient(borrowed.hub_proxy_client) if borrowed.hub_proxy_client is not None else None


def borrowed_identity_check(borrowed: BorrowedRunner) -> IIdentityOnContact | None:
    return borrowed.identity_check


def borrowed_token_identity(borrowed: BorrowedRunner) -> ITokenIdentityReader | None:
    return borrowed.token_identity


def borrowed_hub_token(borrowed: BorrowedRunner) -> ICurrentHubToken | None:
    return borrowed.hub_token


def borrowed_identity_verdict(borrowed: BorrowedRunner) -> ICurrentIdentityVerdict | None:
    return borrowed.identity_verdict


def borrowed_runner_status(borrowed: BorrowedRunner) -> RunnerStatusService | None:
    return borrowed.status


def borrowed_environments(borrowed: BorrowedRunner) -> IReadEnvironmentRepository | None:
    return borrowed.environments


def _lent[T](service: T | None, what: str) -> T:
    """A service a host-free runner child is lent; absent as ``what`` without it."""
    if service is None:
        raise ServiceAbsent(what)
    return service


def borrowed_runner_leases(borrowed: BorrowedRunner) -> LocalLeaseService:
    return _lent(borrowed.leases, "lease service")


def borrowed_runner_transcripts(borrowed: BorrowedRunner) -> TranscriptService:
    return _lent(borrowed.transcripts, "transcript service")


def borrowed_runner_attachments(borrowed: BorrowedRunner) -> AttachmentService:
    return _lent(borrowed.attachments, "attachment service")


def borrowed_runner_git_commits(borrowed: BorrowedRunner) -> GitCommitDeclarationService:
    return _lent(borrowed.git_commit_declarations, "git-commit declaration service")


def borrowed_runner_asks(borrowed: BorrowedRunner) -> AskService | None:
    return borrowed.asks


def borrowed_runner_lease_liveness(borrowed: BorrowedRunner) -> LeaseLivenessService | None:
    return borrowed.lease_liveness


def borrowed_runner_lease_sessions(borrowed: BorrowedRunner) -> LeaseSessionService | None:
    return borrowed.lease_sessions


def borrowed_runner_identity(borrowed: BorrowedRunner) -> ICurrentRunnerIdentity:
    """The served runner's own identity, never the app's."""
    return _lent(borrowed.identity, "runner identity")


def borrowed_runner_trace_status(borrowed: BorrowedRunner) -> LeaseTraceStatusReader:
    return _lent(borrowed.trace_status, "trace status reader")


def borrowed_runner_trace_replay(borrowed: BorrowedRunner) -> LeaseTraceReplay:
    return _lent(borrowed.trace_replay, "trace replay")


def borrowed_required_runner_status(borrowed: BorrowedRunner) -> RunnerStatusService:
    return _lent(borrowed.status, "runner status service")


def borrowed_required_environments(borrowed: BorrowedRunner) -> IReadEnvironmentRepository:
    return _lent(borrowed.environments, RUNNER_STORE)


def borrowed_runner_tokens(borrowed: BorrowedRunner) -> IReadTokenRepository:
    return _lent(borrowed.stores, RUNNER_STORE).tokens


def borrowed_runner_lease_record(borrowed: BorrowedRunner) -> IReadChunkLeaseRepository:
    return _lent(borrowed.stores, RUNNER_STORE).lease_record


def borrowed_runner_takeover_reads(borrowed: BorrowedRunner) -> IReadTakeoverRepository:
    return _lent(borrowed.stores, RUNNER_STORE).takeover


def borrowed_runner_attachment_reads(borrowed: BorrowedRunner) -> IReadAttachmentRepository:
    return _lent(borrowed.stores, RUNNER_STORE).attachments


def borrowed_maybe_ask_reads(borrowed: BorrowedRunner) -> IReadAskRepository | None:
    return borrowed.stores.asks if borrowed.stores is not None else None


def borrowed_runner_ask_reads(borrowed: BorrowedRunner) -> IReadAskRepository:
    return _lent(borrowed.stores, RUNNER_STORE).asks


def borrowed_runner_requeue_reads(borrowed: BorrowedRunner) -> IReadRequeueRepository:
    return _lent(borrowed.stores, RUNNER_STORE).requeue


def borrowed_runner_escalation_reads(borrowed: BorrowedRunner) -> IReadEscalationRepository:
    return _lent(borrowed.stores, RUNNER_STORE).escalations


def borrowed_runner_outbound_reads(borrowed: BorrowedRunner) -> IReadOutboundRepository:
    return _lent(borrowed.stores, RUNNER_STORE).outbound


def borrowed_runner_pause(borrowed: BorrowedRunner) -> PauseService | None:
    return borrowed.pause


def borrowed_runner_floor_clears(borrowed: BorrowedRunner) -> RunnerFloorClearService | None:
    return borrowed.floor_clears


def borrowed_runner_takeover(borrowed: BorrowedRunner) -> TakeoverService:
    return _lent(borrowed.takeover, "takeover service")


def borrowed_runner_requeue(borrowed: BorrowedRunner) -> RequeueService:
    return _lent(borrowed.requeue, "requeue service")


def borrowed_runner_selftests(borrowed: BorrowedRunner) -> SelfTestService:
    return _lent(borrowed.selftests, "selftest service")


def borrowed_known_harnesses(borrowed: BorrowedRunner) -> IHarnessKnownRegistry:
    """The harnesses a host-free runner child is lent; none known without them."""
    return borrowed.harnesses if borrowed.harnesses is not None else HarnessRegistry({})


def borrowed_self_test_harnesses(borrowed: BorrowedRunner) -> IHarnessSelfTestRegistry:
    """The harnesses a host-free runner child is lent; none to self-test without them."""
    return borrowed.harnesses if borrowed.harnesses is not None else HarnessRegistry({})


def borrowed_harness_health(borrowed: BorrowedRunner) -> IReadHarnessHealth:
    return _lent(borrowed.harness_health, "harness health cache")


def borrowed_runner_flags(flags: Flags) -> FlagsHolder:
    """A host-free runner child's flags: the app's own, which no hub answer moves."""
    return FlagsHolder(flags)


def borrowed_maybe_graph_artifacts(stores: HostReadStores | None) -> IReadGraphArtifactRepository | None:
    return stores.graph_artifacts if stores is not None else None


def served_asks(asks: AskService) -> AskService | None:
    return asks


def served_lease_liveness(liveness: LeaseLivenessService) -> LeaseLivenessService | None:
    return liveness


def served_lease_sessions(sessions: LeaseSessionService) -> LeaseSessionService | None:
    return sessions


def served_ask_reads(asks: IReadAskRepository) -> IReadAskRepository | None:
    return asks


def served_graph_artifacts(graph_artifacts: IReadGraphArtifactRepository) -> IReadGraphArtifactRepository | None:
    return graph_artifacts


def served_identity_verdict(verdict: IdentityVerdictHolder) -> ICurrentIdentityVerdict | None:
    return verdict


def served_runner_status(status: RunnerStatusService) -> RunnerStatusService | None:
    return status


def served_environments(environments: IReadEnvironmentRepository) -> IReadEnvironmentRepository | None:
    return environments


def served_runner_view(
    config: ServedRunnerConfig,
    verdict: ICurrentIdentityVerdict | None,
    status: RunnerStatusService | None,
    environments: IReadEnvironmentRepository | None,
) -> ServedRunnerView:
    return ServedRunnerView(config.config, verdict, status, environments)


#: What answers a resolution of the controlled clock on a host running any other.
CONTROLLED_CLOCK_ABSENT = "controlled clock"
#: What answers a resolution of the invariant check on an app handed none.
HOST_INVARIANTS_ABSENT = "host invariant check"


def app_controlled_clock(clock: IClock) -> ControlledClock:
    """The app's clock, narrowed to the controllable one; absent on a host running any other."""
    if not isinstance(clock, ControlledClock):
        raise ServiceAbsent(CONTROLLED_CLOCK_ABSENT)
    return clock


def host_maybe_readiness(host: HostProcess) -> ReadinessService | None:
    """The host's own readiness, which names its halted runners — not the graph's :class:`ReadinessService`."""
    return host.readiness


def borrowed_host_invariants(check: HostInvariantCheck | None) -> HostInvariantCheck:
    """The invariant check an app built without a host root is handed; absent without one."""
    if check is None:
        raise ServiceAbsent(HOST_INVARIANTS_ABSENT)
    return check


def borrowed_telemetry_receiver(receiver: TelemetryReceiver | None) -> TelemetryReceiver:
    """The worker telemetry receiver an app built without a host root is handed; absent without one."""
    return _lent(receiver, "telemetry receiver")


def borrowed_host_identity(identity: ICurrentHostIdentity | None) -> ICurrentHostIdentity:
    """The host identity an app built without a host root is handed, else one holding none."""
    return identity if identity is not None else HostIdentityHolder()


def borrowed_host_registration(registration: ICurrentHostRegistration | None) -> ICurrentHostRegistration:
    """The host registration an app built without a host root is handed, else one standing unregistered."""
    return registration if registration is not None else HostRegistrationHolder.for_host(registered=False)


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


def host_maybe_hub_tokens(tokens: HubTokens) -> HubTokens | None:
    return tokens


def host_maybe_lane(lane: IReadHostLaneRepository) -> IReadHostLaneRepository | None:
    return lane


def host_maybe_workspace_records(records: IReadHostWorkspaceRecords) -> IReadHostWorkspaceRecords | None:
    return records


def host_maybe_subscription_records(records: IReadHostSubscriptionRecords) -> IReadHostSubscriptionRecords | None:
    return records


def host_maybe_external_usage(usage: IReadExternalUsageRepository) -> IReadExternalUsageRepository | None:
    return usage


def host_maybe_hosted_runners(hosted: IReadHostedRunnerRepository) -> IReadHostedRunnerRepository | None:
    return hosted


def _host_read_stores(stores: HostReadStores | None) -> HostReadStores:
    if stores is None:
        raise ServiceAbsent(RUNNER_STORE)
    return stores


def borrowed_workspace_records(stores: HostReadStores | None) -> IReadHostWorkspaceRecords:
    """The workspace records of the host stores an app built without a host root is handed; absent as the runner
    store without them."""
    return _host_read_stores(stores).workspaces


def borrowed_subscription_records(stores: HostReadStores | None) -> IReadHostSubscriptionRecords:
    """The subscription records of the host stores an app built without a host root is handed; absent as the runner
    store without them."""
    return _host_read_stores(stores).subscriptions


def borrowed_external_usage(stores: HostReadStores | None) -> IReadExternalUsageRepository:
    """The external-usage reads of the host stores an app built without a host root is handed; absent as the runner
    store without them."""
    return _host_read_stores(stores).external_usage


def borrowed_maybe_lane(stores: HostReadStores | None) -> IReadHostLaneRepository | None:
    return stores.host_lane if stores is not None else None


def borrowed_maybe_workspace_records(stores: HostReadStores | None) -> IReadHostWorkspaceRecords | None:
    return stores.workspaces if stores is not None else None


def borrowed_maybe_subscription_records(stores: HostReadStores | None) -> IReadHostSubscriptionRecords | None:
    return stores.subscriptions if stores is not None else None


def borrowed_maybe_external_usage(stores: HostReadStores | None) -> IReadExternalUsageRepository | None:
    return stores.external_usage if stores is not None else None


def borrowed_maybe_hosted_runners(stores: HostReadStores | None) -> IReadHostedRunnerRepository | None:
    return stores.hosted_runners if stores is not None else None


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


def floor_clear_service(stores: RunnerStores, config: RunnerConfig, clock: IClock) -> RunnerFloorClearService:
    """The runner's floor clears, over the first subscription it names."""
    subscriptions = config.resolved_subscriptions()
    return RunnerFloorClearService(stores.usage_limits, subscriptions[0].slug if subscriptions else None, clock)


def runner_floor_clears(stores: RunnerStores, built: BuiltRunner, clock: IClock) -> RunnerFloorClearService:
    return floor_clear_service(stores, built.config, clock)


def selftest_service(
    children: IChildProcesses,
    process: LinuxProcessProbe,
    clock: IClock,
    monotonic_clock: IMonotonicClock,
    tool_profile: IToolProfile,
    stores: RunnerStores | None,
) -> SelfTestService:
    """The adapter-drift canary, its scratch ``git`` launched under ``tool_profile``; without stores it records no
    durable outcome."""
    return SelfTestService(
        scratch_git=SubprocessScratchGit(children, tool_profile),
        process=process,
        elicitation_replies=ElicitationFiles(root=""),
        clock=clock,
        monotonic_clock=monotonic_clock,
        results=stores.selftest_results if stores is not None else None,
    )


def runner_selftests(
    children: IChildProcesses,
    process: LinuxProcessProbe,
    clock: IClock,
    monotonic_clock: IMonotonicClock,
    tool_profile: ToolProfileHolder,
    stores: RunnerStores,
) -> SelfTestService:
    return selftest_service(children, process, clock, monotonic_clock, tool_profile, stores)


def harnesses_for_lease(harness_sets: HarnessSets, lease_id: str) -> HarnessRegistry:
    """The running worker's assembly, falling back to the current assembly after release or restart."""
    return harness_sets.owner(lease_id).registry


def runner_lease_service(clock: IClock, process: LinuxProcessProbe, stores: RunnerStores) -> LocalLeaseService:
    """The runner's lease reads."""
    read_stores = RunnerReadStores.of(stores)
    return LocalLeaseService(
        clock,
        process,
        lease_record=read_stores.lease_record,
        liveness=read_stores.liveness,
        asks=read_stores.asks,
        environments=read_stores.environments,
        overload=read_stores.overload,
        elicitations=read_stores.elicitations,
        git_commits=read_stores.git_commit_declarations,
        takeovers=read_stores.takeover,
        escalations=read_stores.escalations,
    )


def runner_transcripts(
    stores: RunnerStores,
    harness_sets: HarnessSets,
    workspaces: HostWorkspaces,
    archived: ArchivedTranscriptClient,
) -> TranscriptService:
    """The runner's transcripts, each lease's read through the harness set it ran under."""

    def transcripts_for_lease(lease_id: str) -> HarnessTranscriptRepositories:
        stamp = stores.liveness.latest_spawn_settings([lease_id]).get(lease_id)
        return HarnessTranscriptRepositories(
            harnesses_for_lease(harness_sets, lease_id), stamp.transcripts_root if stamp else None
        )

    def transcripts_for_invocation(lease_id: str, generation: int) -> HarnessTranscriptRepositories:
        stamp = stores.liveness.spawn_settings(lease_id, generation)
        registry = harness_sets.owner(lease_id, generation).registry
        return HarnessTranscriptRepositories(registry, stamp.transcripts_root if stamp else None)

    return TranscriptService(
        leases=stores.lease_record,
        transcript_ledger=stores.transcript_ledger,
        environments=stores.environments,
        transcripts=HarnessTranscriptRepositories(harness_sets.current.registry),
        transcripts_for_lease=transcripts_for_lease,
        transcripts_for_invocation=transcripts_for_invocation,
        archived=HttpArchivedTranscriptRepository(archived.client),
        workspaces=workspaces,
    )


def runner_takeover(
    clock: IClock,
    process: LinuxProcessProbe,
    stores: RunnerStores,
    built: BuiltRunner,
    harness_sets: HarnessSets,
    workspaces: HostWorkspaces,
    events: IRunnerEventPublisher | None,
) -> TakeoverService:
    return TakeoverService(
        clock,
        process,
        takeover=stores.takeover,
        elicitations=stores.elicitations,
        local_api_url=built.config.local_api_url,
        harnesses_for_lease=functools.partial(harnesses_for_lease, harness_sets),
        workspaces=workspaces,
        events=events,
    )


def runner_requeue(stores: RunnerStores, clock: IClock) -> RequeueService:
    return RequeueService(stores.requeue, clock)


def runner_attachments(
    stores: RunnerStores, clock: IClock, proxy: HubProxyClient, verdict: IdentityVerdictHolder
) -> AttachmentService:
    return AttachmentService(
        stores.attachments,
        clock,
        stores.outbound,
        stores.lease_lock,
        stage_check=VerifiedHubClient(HttpHubClient(proxy.client), verdict),
    )


def runner_git_commit_declarations(
    stores: RunnerStores, clock: IClock, workspaces: HostWorkspaces
) -> GitCommitDeclarationService:
    """Takes the workspaces too: a declaration is checked against the environment's repo manifest."""
    return GitCommitDeclarationService(
        stores.git_commit_declarations,
        clock,
        workspaces,
        outbound=stores.outbound,
        lease_lock=stores.lease_lock,
    )


def runner_trace_status(
    settings: TracingSettings,
    stores: RunnerStores,
    clock: IClock,
    receiver: TelemetryReceiver,
    built: BuiltRunner,
    harness_sets: HarnessSets,
) -> LeaseTraceStatusReader:
    return LeaseTraceStatusReader(
        settings=settings,
        leases=RunnerReadStores.of(stores).lease_traces,
        clock=clock,
        receiver=receiver.span_counter,
        replay_max_window=built.config.tracing.replay_max_window,
        harness_telemetry=harness_sets.current.telemetry,
        harness_span_receiver=receiver.harness_span_counter,
        metric_receiver=receiver.metric_bounds.counter,
        log_receiver=receiver.log_bounds.counter,
    )


def runner_settings_authoring(
    reader: RunnerSettingsReader | None, stores: RunnerStores
) -> RunnerSettingsAuthoring | None:
    """The runner's settings writes, over its settings reader; none without one."""
    if reader is None:
        return None
    return RunnerSettingsAuthoring(reader, stores.settings, HOST_REGISTRY)
