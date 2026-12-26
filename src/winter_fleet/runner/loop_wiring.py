"""Reconciliation-loop wiring (``bzh:dependency-injection``).

Each runner child registers its :class:`LoopContextFactory` and :class:`RunnerStepper` at runner lifetime: the
hosted drivers and the app borrow the stepper, and a standalone command runs over a child it opened itself."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Hashable, Iterator
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from datetime import timedelta, tzinfo
from functools import cache, partial
from typing import Protocol, TypeVar

import httpx2

from winter_fleet.foundation.clock import IClock, IMonotonicClock
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.platform_tracing.handle import IPlatformTracing
from winter_fleet.foundation.platform_tracing.tracer import IPlatformTracer, NoopPlatformTracer
from winter_fleet.foundation.registry.scopes import OwnedChild
from winter_fleet.foundation.trace_export.settings import TracingSettings
from winter_fleet.runner.composition import RunnerHarnessKey, served_runner_config
from winter_fleet.runner.config import RunnerConfig, SubscriptionDeclaration
from winter_fleet.runner.environments.internal.git import SubprocessEnvGit
from winter_fleet.runner.environments.internal.subprocess_worktree_git import (
    WORKTREE_GIT_TIMEOUT,
    SubprocessWorktreeGit,
)
from winter_fleet.runner.environments.repository import IReadEnvironmentRepository
from winter_fleet.runner.environments.workspaces import HostWorkspaces
from winter_fleet.runner.events.publisher import IRunnerEventPublisher
from winter_fleet.runner.harness.capability_snapshot import default_harness_id
from winter_fleet.runner.harness.harness_set import (
    RECOVERY_RETRY_SECONDS,
    HarnessAssemblyKey,
    HarnessSet,
    HarnessSets,
    WorkerInvocation,
)
from winter_fleet.runner.harness.registry import IHarnessRegistry
from winter_fleet.runner.host_config import BuiltRunner
from winter_fleet.runner.host_layout import (
    ELICITATION_OUTPUT_DIRNAME,
    LEGACY_WORKER_SCRATCH_DIRNAME,
    WORKER_SCRATCH_DIRNAME,
    WORKER_STDOUT_DIRNAME,
)
from winter_fleet.runner.host_settings_reader import HostSettingsReader
from winter_fleet.runner.hub.chunk_status_cache import ReadThroughChunkViews
from winter_fleet.runner.hub.client import BindingDeclaration, IHubClient, ITokenIdentityReader
from winter_fleet.runner.hub.flags import FlagsHolder
from winter_fleet.runner.hub.held_token import HubTokenHolder
from winter_fleet.runner.hub.host_registration import HostRegistrationHolder
from winter_fleet.runner.hub.hub_version import HubVersionHolder
from winter_fleet.runner.hub.identity import ICurrentRunnerIdentity, IdentityVerdictHolder, RunnerIdentityHolder
from winter_fleet.runner.hub.internal.http_hub import HeldTokenAuth, HttpHubClient
from winter_fleet.runner.hub.mark_reports import MarkReports
from winter_fleet.runner.hub.outbound_buffer import IReadOutboundRepository
from winter_fleet.runner.hub.served_projects import IReadServedProjectsRepository
from winter_fleet.runner.hub.verified import VerifiedHubClient
from winter_fleet.runner.leases.asks import IReadAskRepository
from winter_fleet.runner.leases.elicitation import IWriteElicitationRepository
from winter_fleet.runner.leases.escalations import IReadEscalationRepository
from winter_fleet.runner.leases.internal.worker_stdout_files import WorkerStdoutFiles
from winter_fleet.runner.leases.liveness import IReadLeaseLivenessRepository
from winter_fleet.runner.leases.model import Lease
from winter_fleet.runner.leases.overload import IReadOverloadRepository
from winter_fleet.runner.leases.record import IReadChunkLeaseRepository, IReadLeaseRecordRepository
from winter_fleet.runner.leases.resume_intent import IWriteLeaseResumeIntentRepository
from winter_fleet.runner.leases.session import IReadLeaseSessionRepository
from winter_fleet.runner.lifecycle.daemon_liveness import IReadDaemonLivenessRepository
from winter_fleet.runner.lifecycle.env_release import EnvironmentRelease
from winter_fleet.runner.lifecycle.identity_check import IdentityCheck
from winter_fleet.runner.lifecycle.judgement.internal.elicitation_files import ElicitationFiles
from winter_fleet.runner.lifecycle.judgement.internal.subprocess_check_runner import SubprocessCheckRunner
from winter_fleet.runner.lifecycle.orphan import orphan_session
from winter_fleet.runner.lifecycle.registration import ISeedRunnerSettings
from winter_fleet.runner.lifecycle.resume_intents import ResumeIntents, ResumeIntentStores
from winter_fleet.runner.lifecycle.session import HarnessSelector, SessionResolver
from winter_fleet.runner.lifecycle.session_reconcile import SessionReconcile, SessionReconcileStores
from winter_fleet.runner.lifecycle.shell_run import drain_shell
from winter_fleet.runner.lifecycle.shell_runs import ShellRuns
from winter_fleet.runner.lifecycle.shutdown_drain import ShutdownDrain
from winter_fleet.runner.lifecycle.takeover import IReadTakeoverRepository, IWriteTakeoverRepository, TakeoverRecovery
from winter_fleet.runner.loop.context import LoopConfig, LoopContext, ResolvedSubscription, lease_transcript_source
from winter_fleet.runner.loop.host_tick import HostTickInForce
from winter_fleet.runner.loop.retention_floor import RetentionPasses
from winter_fleet.runner.loop.step_passes import PassResult, StepLock, TickInProgress, ended
from winter_fleet.runner.loop.tick import tick
from winter_fleet.runner.loop.wake import IntervalWait, Wait, WakeSignal
from winter_fleet.runner.marks.model import MarkSetting
from winter_fleet.runner.process.check_supervisor import ICheckSupervision
from winter_fleet.runner.process.child_env import StepToolProfile
from winter_fleet.runner.process.child_processes import IChildProcesses
from winter_fleet.runner.process.internal.linux_process_probe import LinuxProcessProbe
from winter_fleet.runner.process.internal.worker_scratch_dirs import WorkerScratchDirs
from winter_fleet.runner.process.probe import IProcessProbe
from winter_fleet.runner.settings_reader import RunnerSettingsReader
from winter_fleet.runner.status.settings import StatusSettings
from winter_fleet.runner.status.view import RunnerStatusService
from winter_fleet.runner.store.runner_bound import RunnerBoundConnections
from winter_fleet.runner.stores import HostStores, RunnerStores
from winter_fleet.runner.throttle.gate import GateConfig, GateReadContext, ThrottleGate
from winter_fleet.runner.throttle.pause import IReadPauseRepository, PauseService
from winter_fleet.runner.throttle.usage_limits import (
    IReadRunnerUsageLimitRepository,
    IReadSubscriptionUsageLimitRepository,
)
from winter_fleet.runner.tracing.platform import identity_stamp
from winter_fleet.runner.tracing.sweep import LeaseTraceSweep
from winter_fleet.runner.transcripts.transcript_backfill import (
    TranscriptBackfill,
    TranscriptBackfillReport,
    TranscriptReshipReport,
)
from winter_fleet.runner.transcripts.transcript_pump import TranscriptPump
from winter_fleet.runner.usage.recorder import UsageRecorder, UsageRecorderHarnesses
from winter_fleet.runner.usage.repository import IReadExternalUsageRepository, IReadUsageRepository

_log = get_logger("winter_fleet.runner.loop")

_T = TypeVar("_T")


class ILoopContextFactory(Protocol):
    """Builds one pass's :class:`LoopContext` from that pass's own values."""

    def build(
        self,
        config: RunnerConfig,
        hub: IVerifiableHubClient,
        *,
        harness_set: HarnessSet,
        tracer: IPlatformTracer | None = None,
        runner_prompt: str | None = None,
    ) -> LoopContext: ...


@dataclass(frozen=True)
class LoopContextFactory:
    """A runner's loop collaborators over its runner-lifetime capabilities.

    What a build is handed — config, hub client, tracer, harness set — and what derives from it is held only by the
    context it returns, never by the factory."""

    stores: RunnerStores
    host_stores: HostStores
    #: The hub id the runner's stores are bound to.
    runner_id: str
    workspaces: HostWorkspaces
    clock: IClock
    process: IProcessProbe
    supervision: ICheckSupervision
    children: IChildProcesses
    identity: RunnerIdentityHolder
    identity_verdict: IdentityVerdictHolder
    hub_token: HubTokenHolder
    flags: FlagsHolder
    hub_version: HubVersionHolder
    settings_seed: ISeedRunnerSettings | None
    harness_sets: HarnessSets
    events: IRunnerEventPublisher | None
    trace_settings: TracingSettings
    platform_tracing: IPlatformTracing
    host_zone: tzinfo
    host_registration: HostRegistrationHolder
    env_release: EnvironmentRelease
    pause: PauseService
    marks: MarkReports

    def build(
        self,
        config: RunnerConfig,
        hub: IVerifiableHubClient,
        *,
        harness_set: HarnessSet,
        tracer: IPlatformTracer | None = None,
        runner_prompt: str | None = None,
    ) -> LoopContext:
        """Wire a :class:`LoopContext` over ``config`` and ``harness_set``; the caller owns the ``httpx2.Client``
        behind ``hub``.

        ``tracer`` is the tick's span seam, absent by default. ``runner_prompt`` is ``config``'s prompt already
        resolved by the caller, else it is read now."""
        runner_prompt = config.resolved_runner_prompt() if runner_prompt is None else runner_prompt
        stores, workspaces, harnesses, clock = self.stores, self.workspaces, harness_set.registry, self.clock
        # A startup guard: this composition's transcripts lane requires the default
        # harness's own binding to resolve one, not merely to be registered at all.
        default_id = default_harness_id(harnesses)
        if default_id is not None:
            harnesses.transcript_source(default_id)
        # Each subscription declaration the runner reads; the host samples them.
        resolved_subscriptions = tuple(
            ResolvedSubscription(
                slug=declaration.slug,
                name=declaration.name,
                provider=declaration.provider,
                sample_interval_seconds=declaration.sample_interval_seconds,
                unconfirmed_grace_seconds=declaration.unconfirmed_grace_seconds,
                assumed_reset_seconds=declaration.assumed_reset_seconds,
            )
            for declaration in config.resolved_subscriptions()
        )
        # The per-lease harness-stdout directory, created once here so a worker's
        # stdout redirect target always exists by the time a spawn/resume opens it.
        worker_stdout_dir = config.root / WORKER_STDOUT_DIRNAME
        worker_stdout_dir.mkdir(parents=True, exist_ok=True)
        # The detached elicitation's own output directory — load-bearing,
        # so it is always created, unlike `worker_stdout_dir`'s empty-disables convention.
        elicitation_output_dir = config.root / ELICITATION_OUTPUT_DIRNAME
        elicitation_output_dir.mkdir(parents=True, exist_ok=True)
        # Reuse active legacy payloads; new leases reserve compact paths in the effective root.
        worker_scratch_root = config.worker_scratch_root or config.root / WORKER_SCRATCH_DIRNAME
        _worker_scratch = WorkerScratchDirs(
            str(worker_scratch_root),
            runner_id=self.runner_id,
            legacy_root=str(config.root / LEGACY_WORKER_SCRATCH_DIRNAME),
            legacy_owned=lambda lease_id: stores.lease_record.lease(lease_id) is not None,
        )
        # The tool profile the runner's own `git` and check commands launch under: no lease identity.
        tool_env = config.tool_env(self.trace_settings)
        loop_config = LoopConfig(
            node_defaults=config.node_defaults,
            runner_name=config.name,
            runner_id=self.runner_id,
            public_url=config.public_url,  # this runner's own federation identity
            redirect_uris=config.redirect_uris,
            local_api_url=replace(config, runner_id=self.runner_id).local_api_url,
            gates=config.gates,
            projects=config.projects,
            bindings=(
                None
                if config.bindings is None
                else tuple(BindingDeclaration(b.project, b.workspace) for b in config.bindings)
            ),
            agents=config.agents,
            subscription=resolved_subscriptions[0].slug if resolved_subscriptions else None,
            mark=MarkSetting(config.mark_emoji, config.mark_icon_file),
            declares_subscriptions=not self.host_registration.current().registered(),
            throttle=config.throttle,
            host_zone=self.host_zone,
            runner_prompt=runner_prompt,
            worker_stdout_dir=str(worker_stdout_dir),
            worker_stdout_retention_days=config.worker_stdout_retention_days,
            outbound_retention_days=config.outbound_retention_days,
            heartbeat_retention_days=config.heartbeat_retention_days,
            execution_observation_retention_days=config.execution_observation_retention_days,
            usage_sample_retention_days=config.usage_sample_retention_days,
            credential_renewal_retention_days=config.credential_renewal_retention_days,
            shutdown_drain_seconds=config.shutdown_drain_seconds,
            hung_after_seconds=config.hung_after_seconds,
            no_progress_after_seconds=config.no_progress_after_seconds,
            elicitation_output_dir=str(elicitation_output_dir),
            chunk_cap_usd=config.chunk_cap_usd,
            runner_ceiling_usd=config.runner_ceiling_usd,
            runner_ceiling_window_hours=config.runner_ceiling_window_hours,
            context_warn_tokens=config.context_warn_tokens,
            context_sample_interval_seconds=config.context_sample_interval_seconds,
            judgement_verdict_stale_after_seconds=config.judgement_verdict_stale_after_seconds,
            overload_backoff_base_seconds=config.overload_backoff_base_seconds,
            overload_backoff_cap_seconds=config.overload_backoff_cap_seconds,
            overload_attempts=config.overload_attempts,
            harness_identity_timeout_seconds=config.harness_identity_timeout_seconds,
            runner_dir=str(config.root),
            transcripts_ship=config.transcripts_ship,
            transcript_record_max_bytes=config.transcript_record_max_bytes,
            transcript_chunk_max_bytes=config.transcript_chunk_max_bytes,
            queue_strict=config.queue_strict,
            platform_tracing=self.platform_tracing.enabled,
            worker_program_tracing=self.platform_tracing.enabled and config.tracing.worker_programs,
        )
        _worker_files = WorkerStdoutFiles(str(worker_stdout_dir), stores.liveness)
        _elicitation_files = ElicitationFiles(str(elicitation_output_dir))
        # Every hub call but the identity read waits on the process's verdict.
        verified = VerifiedHubClient(hub, self.identity_verdict)
        return LoopContext(
            stores=stores,
            host_stores=self.host_stores,
            clock=clock,
            hub=verified,
            identity=self.identity,
            settings_seed=self.settings_seed,
            token_identity=hub,
            identity_verdict=self.identity_verdict,
            hub_token=self.hub_token,
            flags=self.flags,
            hub_version=self.hub_version,
            # The non-memoizing default — only `tick()` itself upgrades this per call.
            chunk_views=ReadThroughChunkViews(verified),
            workspaces=workspaces,
            subscriptions=resolved_subscriptions,
            process=self.process,
            worktree_git=SubprocessWorktreeGit(
                SubprocessEnvGit(children=self.children, env=tool_env, timeout=WORKTREE_GIT_TIMEOUT)
            ),
            # The check-runner seam — see `src/winter_fleet/runner/lifecycle/judgement/check_runner.py`.
            check_runner=SubprocessCheckRunner(
                children=self.children,
                env=StepToolProfile(tool_env, self.flags.marks_sessions),
                tail_chars=config.judgement_check_output_chars,
            ),
            config=loop_config,
            worker_files=_worker_files,
            elicitation_files=_elicitation_files,
            worker_scratch=_worker_scratch,
            shell_runs=ShellRuns(self.supervision),
            usage=UsageRecorder(
                leases=stores.liveness,
                usage=stores.usage,
                clock=clock,
                worker_files=_worker_files,
                workspaces=workspaces,
                harnesses=harnesses,
                invocation_boundaries=stores.invocation_boundaries,
                invocation_registry=UsageRegistryLookup(self.harness_sets, harnesses),
                transcripts_wired=True,
                events=self.events,
            ),
            sessions=SessionResolver(
                leases=stores.session,
                harnesses=harnesses,
                transcripts_wired=True,
                transcript_for_lease=partial(lease_transcript_source, self.harness_sets, stores.liveness),
            ),
            harness_selector=HarnessSelector(harnesses=harnesses, health=harness_set.health),
            env_release=self.env_release,
            pause=self.pause,
            marks=self.marks,
            # The startup guard above already resolved the default harness's transcript
            # source (or raised) — this composition's transcripts lane is always wired.
            transcripts_wired=True,
            events=self.events,
            harnesses=harnesses,
            harness_sets=self.harness_sets,
            # The selected set owns these caches across ticks.
            harness_versions=harness_set.versions,
            harness_health=harness_set.health,
            # Built once per context; the stepper carries it across its rebuilds.
            retention_passes=RetentionPasses(),
            tracer=tracer or NoopPlatformTracer(),
        )


def loop_context_factory(
    stores: RunnerStores,
    connections: RunnerBoundConnections,
    host_stores: HostStores,
    clock: IClock,
    process: LinuxProcessProbe,
    supervision: ICheckSupervision,
    children: IChildProcesses,
    platform_tracing: IPlatformTracing,
    host_zone: tzinfo,
    host_registration: HostRegistrationHolder,
    workspaces: HostWorkspaces,
    identity: RunnerIdentityHolder,
    identity_verdict: IdentityVerdictHolder,
    hub_token: HubTokenHolder,
    flags: FlagsHolder,
    hub_version: HubVersionHolder,
    settings_seed: ISeedRunnerSettings | None,
    harness_sets: HarnessSets,
    events: IRunnerEventPublisher | None,
    trace_settings: TracingSettings,
    env_release: EnvironmentRelease,
    pause: PauseService,
    marks: MarkReports,
) -> LoopContextFactory:
    """A runner child's loop-context factory over its host's registrations and its own."""
    return LoopContextFactory(
        stores=stores,
        host_stores=host_stores,
        runner_id=connections.bound_runner_id(),
        workspaces=workspaces,
        clock=clock,
        process=process,
        children=children,
        supervision=supervision,
        identity=identity,
        identity_verdict=identity_verdict,
        hub_token=hub_token,
        flags=flags,
        hub_version=hub_version,
        settings_seed=settings_seed,
        harness_sets=harness_sets,
        events=events,
        trace_settings=trace_settings,
        platform_tracing=platform_tracing,
        host_zone=host_zone,
        host_registration=host_registration,
        env_release=env_release,
        pause=pause,
        marks=marks,
    )


def open_runner_stepper(
    built: BuiltRunner,
    clock: IClock,
    monotonic_clock: IMonotonicClock,
    platform_tracing: IPlatformTracing,
    lease_records: IReadChunkLeaseRepository,
    liveness: IReadLeaseLivenessRepository,
    settings_reader: RunnerSettingsReader | None,
    harness_key: RunnerHarnessKey,
    harness_sets: HarnessSets,
    hub_token: HubTokenHolder,
    identity: RunnerIdentityHolder,
    trace_sweep: LeaseTraceSweep | None,
    contexts: LoopContextFactory,
    host_settings: HostSettingsReader,
) -> Iterator[RunnerStepper]:
    """The runner's stepper, closed with its child."""
    stepper = RunnerStepper(
        built.config,
        settings_reader=settings_reader,
        harness_key=harness_key,
        harness_sets=harness_sets,
        lease_records=lease_records,
        liveness=liveness,
        hub_token=hub_token,
        platform_tracing=platform_tracing,
        tracer=_runner_tracer(platform_tracing, identity),
        trace_sweep=trace_sweep,
        clock=clock,
        monotonic_clock=monotonic_clock,
        contexts=contexts,
        timeout=_hub_timeout(host_settings),
    )
    try:
        yield stepper
    finally:
        stepper.close()


def _hub_timeout(host_settings: HostSettingsReader) -> Callable[[], float]:
    """The live hub-call timeout: ``hub_timeout_seconds`` at the host record's current revision."""
    return host_settings.live(lambda config: config.hub_timeout_seconds)


def _runner_tracer(platform_tracing: IPlatformTracing, identity: ICurrentRunnerIdentity) -> IPlatformTracer:
    """The host's platform tracer, each span it opens stamped as this runner."""
    return platform_tracing.stamped(identity_stamp(identity))


def tick_once(runner: OwnedChild) -> None:
    """Run one synchronous tick through the borrowed runner child's stepper, which the child still owns."""
    runner.resolver.get(RunnerStepper).tick_once()


def with_loop_context[T](runner: OwnedChild, use: Callable[[LoopContext], T]) -> T:
    """Run ``use`` on one context over the borrowed runner child, left open, and a hub client of this thread's own,
    closed after — the standalone verbs' one shared lifecycle."""
    resolver = runner.resolver
    config = resolver.get(BuiltRunner).config
    contexts = resolver.get(LoopContextFactory)
    platform_tracing = resolver.get(IPlatformTracing)
    with httpx2.Client(
        base_url=config.hub_url,
        timeout=_hub_timeout(resolver.get(HostSettingsReader))(),
        auth=HeldTokenAuth(resolver.get(HubTokenHolder)),
    ) as client:
        platform_tracing.instrument_client(client)
        ctx = contexts.build(
            config,
            HttpHubClient(client),
            harness_set=resolver.get(HarnessSets).current,
            tracer=_runner_tracer(platform_tracing, resolver.get(RunnerIdentityHolder)),
        )
        return use(ctx)


def backfill_transcripts(runner: OwnedChild, *, dry_run: bool, limit: int | None = None) -> TranscriptBackfillReport:
    """Run one transcript-backfill pass — the operator verb's own entry, wired here rather than at the CLI so the
    composition root stays the one place a context is built."""
    return with_loop_context(
        runner,
        lambda ctx: TranscriptBackfill(_identity_checked(ctx), TranscriptPump(ctx)).run(dry_run=dry_run, limit=limit),
    )


def reship_transcript(runner: OwnedChild, segment_id: str) -> TranscriptReshipReport:
    """Re-ship one already-imported segment — wired here for the reason above."""
    return with_loop_context(
        runner, lambda ctx: TranscriptBackfill(_identity_checked(ctx), TranscriptPump(ctx)).reship(segment_id)
    )


def _identity_checked(ctx: LoopContext) -> LoopContext:
    """``ctx`` after the identity check an operator verb's own process owes before its first other hub call —
    the tick's head, run once: until it matches, the context's hub answers every call as an outage."""
    IdentityCheck(ctx).run()
    return ctx


class IVerifiableHubClient(IHubClient, ITokenIdentityReader, Protocol):
    """A hub client that also answers the identity read the tick's identity check asks."""


@dataclass(frozen=True)
class UsageRegistryLookup:
    owners: HarnessSets | None
    fallback: UsageRecorderHarnesses

    def __call__(self, lease_id: str, generation: int, judge: bool) -> UsageRecorderHarnesses:
        if self.owners is None:
            return self.fallback
        return self.owners.owner(lease_id, generation, judge=judge).registry


class ResumeMarkingStores(ResumeIntentStores, SessionReconcileStores, Protocol):
    """The runner stores the restart-resume hooks read and write: the resume marks, the drain's leases, and the
    takeovers and elicitations a crash interrupted."""

    @property
    def takeover(self) -> IWriteTakeoverRepository: ...
    @property
    def elicitations(self) -> IWriteElicitationRepository: ...


@dataclass(frozen=True)
class _ResumeMarkingPorts:
    lease_record: IReadChunkLeaseRepository
    asks: IReadAskRepository
    outbound: IReadOutboundRepository
    elicitations: IWriteElicitationRepository
    overload: IReadOverloadRepository
    liveness: IReadLeaseLivenessRepository
    takeover: IWriteTakeoverRepository
    session: IReadLeaseSessionRepository
    resume_intent: IWriteLeaseResumeIntentRepository


@dataclass(frozen=True)
class _OrphanScope:
    harnesses: IHarnessRegistry
    stores: ResumeMarkingStores
    invocation_harnesses: HarnessSets | None = None

    def harnesses_for_lease(self, lease_id: str) -> IHarnessRegistry:
        if self.invocation_harnesses is None:
            return self.harnesses
        generation = self.stores.liveness.lease_generation(lease_id)
        return self.invocation_harnesses.owner(lease_id, generation).registry

    def harnesses_for_judge(self, lease_id: str) -> IHarnessRegistry:
        return self.harnesses_for_lease(lease_id)


@dataclass(frozen=True)
class ResumeMarking:
    """The ``host`` command's two restart-resume hooks (#12, #13), each over its own store.

    Store-only — no hub, no workspace provider."""

    stores: ResumeMarkingStores
    #: The host daemon's last beat, which a crash-orphaned session's staleness is measured against.
    daemon_liveness: IReadDaemonLivenessRepository
    clock: IClock
    process: IProcessProbe
    #: The runner's harness owners, each killed survivor's session is orphaned through.
    harnesses: IHarnessRegistry
    #: The drain's budget, read as a shutdown starts its drain.
    drain_seconds: Callable[[], float] = field(kw_only=True)
    #: The hung cutoff, read as a startup judges which sessions a crash orphaned.
    hung_after: Callable[[], timedelta] = field(kw_only=True)
    #: The drain's injected wait (``bzh:injected-clock``) — a test steps `clock` from here.
    sleep: Callable[[float], None] = time.sleep
    invocation_harnesses: HarnessSets | None = None

    def on_shutdown(self) -> int:
        """Mark in-flight leases as the daemon exits gracefully, then drain their workers:
        SIGINT each marked lease's process group, wait out the shared deadline, SIGKILL any
        survivor. An ungraceful ``kill -9`` never reaches this path, which is the intended
        scope boundary."""
        marked = ResumeIntents(self.stores).mark_graceful(now=self.clock.now())
        if marked:
            self._drain()
        return marked

    def _drain(self) -> None:
        marked_ids = self.stores.resume_intent.resume_intent_lease_ids()
        leases = list(self.stores.lease_record.active_leases_for(marked_ids).values())
        orphan = partial(
            orphan_session, _OrphanScope(self.harnesses, self.stores, self.invocation_harnesses), via="shutdown"
        )
        ShutdownDrain(
            process=self.process,
            clock=self.clock,
            sleep=self.sleep,
            orphan=orphan,
            deadline_seconds=self.drain_seconds(),
        ).run(leases)

    def on_startup(self) -> int:
        """Mark the sessions a crash orphaned, before the loop starts — the ungraceful
        counterpart, needing a process probe as well as the store."""
        return ResumeIntents(self.stores).mark_crashed(
            process=self.process, liveness=self.daemon_liveness, now=self.clock.now(), stale_after=self.hung_after()
        )

    def reconcile_sessions(self) -> int:
        """Stop every turn a crash left running without its worker, returning how many — run after
        :meth:`recover_takeovers` (so an interrupted takeover no longer holds) and before any restart resume."""
        registry = (
            self.invocation_harnesses.current.registry if self.invocation_harnesses is not None else self.harnesses
        )
        return SessionReconcile(self.stores, registry, self.process).run()

    def recover_takeovers(self) -> int:
        """Finish and end every takeover a crash interrupted mid-entry — run after :meth:`on_startup` (whose
        marking skips the held lease) and before any thread or request can begin an entry."""
        return TakeoverRecovery(
            takeover=self.stores.takeover,
            leases=self.stores.lease_record,
            elicitations=self.stores.elicitations,
            process=self.process,
            clock=self.clock,
        ).run()


def resume_marking(
    lease_record: IReadChunkLeaseRepository,
    asks: IReadAskRepository,
    outbound: IReadOutboundRepository,
    elicitations: IWriteElicitationRepository,
    overload: IReadOverloadRepository,
    liveness: IReadLeaseLivenessRepository,
    takeover: IWriteTakeoverRepository,
    session: IReadLeaseSessionRepository,
    resume_intent: IWriteLeaseResumeIntentRepository,
    daemon_liveness: IReadDaemonLivenessRepository,
    clock: IClock,
    process: IProcessProbe,
    harness_sets: HarnessSets,
    host_settings: HostSettingsReader,
) -> ResumeMarking:
    """A runner child's restart-resume hooks over its stores and harness sets, its current set's owners the ones a
    shutdown-drained survivor is orphaned through."""
    stores = _ResumeMarkingPorts(
        lease_record, asks, outbound, elicitations, overload, liveness, takeover, session, resume_intent
    )
    return ResumeMarking(
        stores,
        daemon_liveness,
        clock,
        process,
        harness_sets.current.registry,
        drain_seconds=host_settings.live(lambda config: config.shutdown_drain_seconds),
        hung_after=host_settings.live(lambda config: config.workers.hung_after),
        invocation_harnesses=harness_sets,
    )


class RunnerStepper:
    """Own the timeout-keyed loop context and retire clients only when both passes are idle.

    Admission and retirement acquire tick, trace, then build locks in that order; construction
    alone holds the build lock. ``bzh:steppable-loop`` owns the loop seam.
    """

    def __init__(
        self,
        config: RunnerConfig,
        *,
        settings_reader: RunnerSettingsReader | None,
        harness_key: Callable[[RunnerConfig], HarnessAssemblyKey] | None,
        harness_sets: HarnessSets,
        lease_records: IReadLeaseRecordRepository,
        liveness: IReadLeaseLivenessRepository,
        hub_token: HubTokenHolder,
        platform_tracing: IPlatformTracing,
        tracer: IPlatformTracer,
        trace_sweep: LeaseTraceSweep | None,
        clock: IClock,
        monotonic_clock: IMonotonicClock,
        contexts: ILoopContextFactory,
        timeout: Callable[[], float],
    ) -> None:
        # Eager so a missing prompt file fails startup (``tests/unit/runner/test_loop_build.py``).
        config.resolved_runner_prompt()
        #: The config of the last context built — the start config until then.
        self._config = config
        self._start_config = config
        self._reader = settings_reader
        self._harness_key = harness_key
        self._harness_sets = harness_sets
        self._lease_records = lease_records
        self._liveness = liveness
        self._hub_token = hub_token
        self._platform_tracing = platform_tracing
        self._tracer = tracer
        self._trace_sweep = trace_sweep
        self._clock = clock
        self._monotonic_clock = monotonic_clock
        self._contexts = contexts
        self._tick_lock = StepLock()
        self._trace_lock = StepLock()
        self._build = threading.Lock()
        self._client: httpx2.Client | None = None
        self._ctx: LoopContext | None = None
        self._ctx_harness_set: HarnessSet | None = None
        self._ctx_harness_key: HarnessAssemblyKey | None = None
        self._timeout = timeout
        self._client_timeout: float | None = None
        self._retired: list[httpx2.Client] = []
        self._closed = False
        #: The host side's version and the runner's revision the held context was built at.
        self._revision: tuple[Hashable, int | None] | None = None
        self.failed_revision: int | None = None
        self.settings_in_force_revision: int | None = None
        self.settings_in_force_since: str | None = None
        self.settings_failure: tuple[int, str, str] | None = None
        self._logged_failure: int | None = None
        self._trace_config = config.tracing
        self._logged_trace_failure: tuple[int | None] | None = None
        self._next_recovery_retry = 0.0

    @property
    def runner_name(self) -> str:
        return self._config.name

    def traces(self) -> bool:
        return self._trace_sweep is not None

    def tick_once(self) -> None:
        """Run a synchronous tick without a trace sweep, propagating failures."""
        with self._tick_lock.hold():
            self._ensure_open()
            self._tick()

    def request(self) -> PassResult:
        try:
            return self._request()
        finally:
            self._retire_idle()

    def _request(self) -> PassResult:
        with ExitStack() as held:
            held.enter_context(self._tick_lock.hold())
            if self.traces():
                held.enter_context(self._trace_lock.hold())
            self._ensure_open()
            clock = self._clock
            started_at = clock.now()
            faults: list[Exception] = []
            for run in (self._tick, self._sweep_traces):
                try:
                    run()
                except Exception as exc:
                    _log.error("tick failed" if run == self._tick else "lease trace sweep failed", detail=str(exc))
                    faults.append(exc)
            joined = RuntimeError("; ".join(str(f) or type(f).__name__ for f in faults)) if faults else None
            return ended(clock, started_at, joined)

    def timed_tick(self) -> None:
        try:
            with self._tick_lock.hold():
                self._ensure_open()
                self._tick()
        except TickInProgress:
            _log.info("tick skipped; another pass is in progress", runner_name=self.runner_name)
        except Exception as exc:  # a bad tick must not kill the daemon
            _log.error("tick failed", detail=str(exc))
        finally:
            self._retire_idle()

    def timed_trace_sweep(self) -> None:
        try:
            with self._trace_lock.hold():
                self._ensure_open()
                self._sweep_traces()
        except TickInProgress:
            _log.info("lease trace sweep skipped; another pass is in progress")
        except Exception as exc:
            get_logger("winter_fleet.runner.trace_export").error("lease trace sweep failed", detail=str(exc))
        finally:
            self._retire_idle()

    def quiesce(self) -> None:
        with self._tick_lock.hold_idle(), self._trace_lock.hold_idle(), self._build:
            self._quiesce()

    def _quiesce(self) -> None:
        # Retirement and host shutdown both quiesce before marking resumable agent leases.
        self._closed = True
        if self._ctx is not None:
            drain_shell(self._ctx, self._monotonic_clock)
        self._close_retired()

    def close(self) -> None:
        with self._tick_lock.hold_idle(), self._trace_lock.hold_idle(), self._build:
            self._quiesce()
            if self._client is not None:
                self._client.close()
                self._client = None
            self._ctx = None
            self._ctx_harness_set = None

    def _close_retired(self) -> None:
        for client in self._retired:
            client.close()
        self._retired.clear()

    def _ensure_open(self) -> None:
        with self._build:
            if self._closed:
                raise RuntimeError("runner stepper is closed")

    def _retire_idle(self) -> None:
        # Called after releasing the pass lock: never recursively acquire it.
        try:
            with self._tick_lock.hold(), self._trace_lock.hold(), self._build:
                self._close_retired()
        except TickInProgress:
            pass

    def _tick(self) -> None:
        tick(self._context())

    def _sweep_traces(self) -> None:
        sweep = self._trace_sweep
        if sweep is None:
            return
        reader = self._reader
        config = self._trace_config
        if reader is None:
            config = self._start_config.tracing
        else:
            revision = None
            try:
                pair = reader.pair_record()
                revision = pair.runner.revision
                config = reader.resolve_pair(pair).tracing
                self._trace_config = config
                self._logged_trace_failure = None
            except Exception as exc:
                if self._logged_trace_failure != (revision,):
                    _log.error("trace sweep settings did not resolve", revision=revision, detail=str(exc))
                    self._logged_trace_failure = (revision,)
        sweep.sweep(config)

    def settings_status(self, read: Callable[[], _T]) -> tuple[_T, int | None, str | None, tuple[int, str, str] | None]:
        """Read the store and the tick's published state without interleaving a rebuild."""
        with self._build:
            return read(), self.settings_in_force_revision, self.settings_in_force_since, self.settings_failure

    def status_settings(self, fallback: StatusSettings) -> StatusSettings:
        """The settings of the last successfully built pass as one snapshot — ``fallback`` before the first."""
        with self._build:
            if self._ctx is None:
                return fallback
            config = self._ctx.config
            return StatusSettings(
                bindings=config.bindings or (),
                agents=config.agents,
                gates=config.gates,
                projects=config.projects,
                subscription=config.subscription,
                throttle=config.throttle,
                host_zone=config.host_zone,
            )

    def _context(self) -> LoopContext:
        with self._build:
            if self._closed:
                raise RuntimeError("runner stepper is closed")
            timeout = self._timeout()
            reader = self._reader
            revision = None
            host_revision: int | None = None
            host_version: Hashable = None
            client: httpx2.Client | None = None
            new_client = False
            try:
                if reader is not None:
                    # Rebuilt when either side of the pair moves: the host's record or records, or the runner's record.
                    pair = reader.pair_record()
                    revision = pair.runner.revision
                    host_revision = pair.host_revision()
                    host_version = pair.host_version()
                    config = reader.resolve_pair(pair)
                else:
                    config = self._config
                # Resolved before a harness set is selected, so a missing prompt file selects none.
                runner_prompt = config.resolved_runner_prompt()
                key = self._harness_key(config) if reader is not None and self._harness_key is not None else None
                if key is not None:
                    key = self._harness_sets.recovery_key(key, self._ctx_harness_key)

                @cache
                def leases() -> list[Lease]:
                    return [
                        lease
                        for lease in self._lease_records.list_active_leases()
                        if lease.session_id is not None and lease.harness_id is not None
                    ]

                def active_ids() -> frozenset[str]:
                    return frozenset(lease.harness_id for lease in leases() if lease.harness_id is not None)

                selected = (
                    self._harness_sets.prepare(key, active_ids) if key is not None else self._harness_sets.current
                )
                now = self._monotonic_clock.monotonic()
                if key is not None:
                    due, self._next_recovery_retry = self._harness_sets.recovery_retry_due(
                        selected, self._ctx_harness_set, now, self._next_recovery_retry
                    )
                    if due and self._harness_sets.recovery_retry_matches(selected, active_ids()):
                        selected = self._harness_sets.retry_recovery(key, active_ids)
                if (
                    self._ctx is not None
                    and self._client_timeout == timeout
                    and self._revision == (host_version, revision)
                    and self._ctx_harness_set is selected
                ):
                    self.failed_revision = None
                    self.settings_failure = None
                    return self._ctx
                active_leases = leases()
                generations = self._liveness.lease_generations([lease.lease_id for lease in active_leases])
                if self._client is not None and self._client_timeout == timeout:
                    client = self._client
                else:
                    client = httpx2.Client(
                        base_url=config.hub_url, timeout=timeout, auth=HeldTokenAuth(self._hub_token)
                    )
                    new_client = True
                    self._platform_tracing.instrument_client(client)
                ctx = self._contexts.build(
                    config,
                    HttpHubClient(client),
                    harness_set=selected,
                    tracer=self._tracer,
                    runner_prompt=runner_prompt,
                )
                ctx = replace(
                    ctx,
                    config=replace(ctx.config, runner_settings_revision=revision, host_settings_revision=host_revision),
                )
                if self._ctx is not None:
                    ctx = replace(
                        ctx,
                        retention_passes=self._ctx.retention_passes,
                        missing_chunk_cursor=self._ctx.missing_chunk_cursor,
                        drain_cursor=self._ctx.drain_cursor,
                        shell_runs=self._ctx.shell_runs,
                    )
            except Exception as exc:
                if new_client and client is not None:
                    client.close()
                self.failed_revision = revision
                if revision is not None and (self.settings_failure is None or self.settings_failure[0] != revision):
                    from winter_fleet.foundation.instants import iso_utc

                    self.settings_failure = (revision, str(exc), iso_utc(self._clock.now()))
                if self._ctx is None or reader is None:
                    raise
                if self._logged_failure != revision:
                    _log.error("runner settings rebuild failed", revision=revision, detail=str(exc))
                    self._logged_failure = revision
                return self._ctx
            if key is not None:
                self._harness_sets.publish(key, selected)
            for lease in active_leases:
                assert lease.harness_id is not None
                self._harness_sets.recover(
                    WorkerInvocation(lease.lease_id, generations.get(lease.lease_id, 0)), lease.harness_id, selected
                )
            if self._client is not None and self._client is not client:
                self._retired.append(self._client)
            self._client = client
            self._client_timeout = timeout
            self._ctx = ctx
            self._ctx_harness_set = selected
            self._ctx_harness_key = key
            self._next_recovery_retry = now + RECOVERY_RETRY_SECONDS
            self._config = config
            self._revision = (host_version, revision)
            if self.settings_in_force_revision != revision or self.settings_in_force_since is None:
                from winter_fleet.foundation.instants import iso_utc

                self.settings_in_force_revision = revision
                self.settings_in_force_since = iso_utc(self._clock.now())
            self.settings_failure = None
            self.failed_revision = None
            self._logged_failure = None
            return self._ctx


class PeriodicDriver:
    """A background thread that ticks the loop through a ``RunnerStepper``, waiting ``interval()`` seconds from the
    end of each tick to the start of the next. ``signal`` wakes a wait to re-read the interval; ``clock`` and ``wait``
    are what the wait is measured and spent on."""

    def __init__(
        self,
        stepper: RunnerStepper,
        *,
        interval: Callable[[], float],
        signal: WakeSignal,
        clock: IMonotonicClock,
        wait: Wait | None = None,
    ) -> None:
        self._stepper = stepper
        self._clock = clock
        self._waits = IntervalWait(
            interval, signal=signal, clock=self._clock, log=_log, label="reconciliation loop", wait=wait
        )
        self._thread = threading.Thread(target=self._run, name="winter-fleet-runner-loop", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        """Signal the loop to stop and wait for any in-flight tick to finish before returning.

        The join is **unbounded** on purpose: the graceful-shutdown resume marking runs
        right after this returns and must not race a live tick writing the same store. A
        tick cannot run forever — every seam it touches is timeout-bounded, including the
        judgement elicitation itself: `judge` launches detached and returns
        immediately rather than blocking a tick on a live model turn. One known exception:
        a fresh OpenCode spawn still blocks the tick synchronously on its own identity
        handshake, bounded by `[harness] identity_timeout_seconds` (default 60s) rather than
        returning immediately — left open by design, since OpenCode self-mints its session
        id with nowhere durable to poll it from until that handshake completes."""
        self._waits.stop()
        self._thread.join()

    def _run(self) -> None:
        name = self._stepper.runner_name
        _log.info("reconciliation loop started", runner_name=name, interval=self._waits.interval())
        while not self._waits.stopped:
            self._stepper.timed_tick()
            if not self._waits.until_due(self._clock.monotonic()):
                break
        _log.info("reconciliation loop stopped", runner_name=name)


@dataclass(frozen=True)
class _GatePorts:
    usage_limits: IReadRunnerUsageLimitRepository
    usage: IReadUsageRepository


@dataclass(frozen=True)
class _GateHostPorts:
    external_usage: IReadExternalUsageRepository
    usage_limits: IReadSubscriptionUsageLimitRepository


def runner_status_service(
    clock: IClock,
    pause: IReadPauseRepository,
    lease_record: IReadChunkLeaseRepository,
    outbound: IReadOutboundRepository,
    environments: IReadEnvironmentRepository,
    asks: IReadAskRepository,
    takeover: IReadTakeoverRepository,
    escalations: IReadEscalationRepository,
    served_projects: IReadServedProjectsRepository,
    usage_limits: IReadRunnerUsageLimitRepository,
    usage: IReadUsageRepository,
    daemon_liveness: IReadDaemonLivenessRepository,
    external_usage: IReadExternalUsageRepository,
    subscription_usage_limits: IReadSubscriptionUsageLimitRepository,
    identity: RunnerIdentityHolder,
    verdict: IdentityVerdictHolder,
    hub_version: HubVersionHolder,
    built: BuiltRunner,
    harness_sets: HarnessSets,
    workspaces: HostWorkspaces,
    zone: tzinfo,
    tick_in_force: HostTickInForce[SubscriptionDeclaration],
    stepper: RunnerStepper,
) -> RunnerStatusService:
    """The runner's status, its settings read through its stepper's settings in force."""
    config = served_runner_config(built)
    subscriptions = config.resolved_subscriptions()
    start_settings = StatusSettings(
        bindings=tuple(BindingDeclaration(b.project, b.workspace) for b in config.bindings or ()),
        agents=config.agents,
        gates=config.gates,
        projects=config.projects,
        subscription=subscriptions[0].slug if subscriptions else None,
        throttle=config.throttle,
        host_zone=zone,
    )

    def throttle_gate(settings: GateConfig) -> ThrottleGate:
        return ThrottleGate(
            GateReadContext(
                stores=_GatePorts(usage_limits, usage),
                host_stores=_GateHostPorts(external_usage, subscription_usage_limits),
                config=settings,
                clock=clock,
                subscriptions=tick_in_force.subscriptions(),
            )
        )

    harnesses = harness_sets.current.registry
    return RunnerStatusService(
        clock,
        pause=pause,
        daemon_liveness=daemon_liveness,
        lease_record=lease_record,
        outbound=outbound,
        environments=environments,
        asks=asks,
        takeover=takeover,
        escalations=escalations,
        identity=identity,
        identity_verdict=verdict,
        hub_version=hub_version,
        served_projects=served_projects,
        runner_name=config.name,
        # The runner's own workspace, as such, read on use: the first its bindings name that the host serves now.
        home_workspace=lambda: workspaces.home(config.bound_workspace_ids),
        settings=lambda: stepper.status_settings(start_settings),
        hub_url=config.hub_url,
        harnesses=harnesses,
        workspaces=workspaces,
        runner_dir=str(config.root),
        throttle_gate=throttle_gate,
    )
