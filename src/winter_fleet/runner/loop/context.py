"""The loop context — the ``(stores, clock, seam clients)`` a step is a function of.

``bzh:steppable-loop`` requires each phase to be a pure function of its parameters,
reading the clock and every seam from them rather than a module global. This bundle is
that parameter object, plus the loop's static config.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, tzinfo
from typing import TYPE_CHECKING

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.flags import FlagRegistry, resolve_flags
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.platform_tracing.tracer import IPlatformTracer, NoopPlatformTracer
from winter_fleet.foundation.roles import domain_model
from winter_fleet.runner.environments.free import FreeEnvironments, IWorkspaceFreeEnvironment
from winter_fleet.runner.environments.workspaces import IWorkspaces
from winter_fleet.runner.environments.worktree import IWorktreeGit
from winter_fleet.runner.events.publisher import IRunnerEventPublisher
from winter_fleet.runner.harness.adapter import declared_identity_timeout_seconds
from winter_fleet.runner.harness.capability_snapshot import (
    HarnessCapability,
    HarnessVersionCache,
    TickCapabilities,
    capability_snapshot,
)
from winter_fleet.runner.harness.harness_set import HarnessSets
from winter_fleet.runner.harness.health_cache import HarnessHealthCache
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.harness.registry import (
    IHarnessExecutionObservationRegistry,
    IHarnessRegistry,
    UnavailableHarnessError,
    UnknownHarnessError,
)
from winter_fleet.runner.harness.spawn_cwd import SpawnCwd
from winter_fleet.runner.harness.transcript import IHarnessTranscriptSource
from winter_fleet.runner.hub.chunk_status_cache import IChunkViews, MissingChunkCursor
from winter_fleet.runner.hub.client import BindingDeclaration, IHubClient, ITokenIdentityReader
from winter_fleet.runner.hub.flags import FlagsHolder
from winter_fleet.runner.hub.held_token import HubTokenHolder
from winter_fleet.runner.hub.hub_version import HubVersionHolder
from winter_fleet.runner.hub.identity import IdentityVerdictHolder, RunnerIdentityHolder
from winter_fleet.runner.hub.mark_reports import MarkReports
from winter_fleet.runner.leases.activity import DEFAULT_HUNG_AFTER_SECONDS, DEFAULT_NO_PROGRESS_AFTER_SECONDS
from winter_fleet.runner.leases.liveness import IReadLeaseLivenessRepository
from winter_fleet.runner.leases.overload import (
    DEFAULT_OVERLOAD_ATTEMPTS,
    DEFAULT_OVERLOAD_BACKOFF_BASE_SECONDS,
    DEFAULT_OVERLOAD_BACKOFF_CAP_SECONDS,
)
from winter_fleet.runner.leases.worker_stdout import IWorkerStdoutFiles
from winter_fleet.runner.lifecycle.drain import DrainCursor
from winter_fleet.runner.lifecycle.env_release import EnvironmentRelease
from winter_fleet.runner.lifecycle.judgement.check_runner import ICheckRunner
from winter_fleet.runner.lifecycle.judgement.elicitation_files import IElicitationFiles
from winter_fleet.runner.lifecycle.node_defaults import RunnerNodeDefaults
from winter_fleet.runner.lifecycle.registration import ISeedRunnerSettings
from winter_fleet.runner.lifecycle.retention import (
    DEFAULT_CREDENTIAL_RENEWAL_RETENTION_DAYS,
    DEFAULT_EXECUTION_OBSERVATION_RETENTION_DAYS,
    DEFAULT_HEARTBEAT_RETENTION_DAYS,
    DEFAULT_OUTBOUND_RETENTION_DAYS,
    DEFAULT_USAGE_SAMPLE_RETENTION_DAYS,
)
from winter_fleet.runner.lifecycle.session import HarnessSelector, SessionResolver
from winter_fleet.runner.lifecycle.shell_runs import ShellRuns
from winter_fleet.runner.lifecycle.shutdown_drain import DEFAULT_SHUTDOWN_DRAIN_SECONDS
from winter_fleet.runner.loop.retention_floor import RetentionPasses
from winter_fleet.runner.marks.model import MarkSetting
from winter_fleet.runner.process.probe import IProcessProbe
from winter_fleet.runner.process.worker_scratch import IWorkerScratchDirs
from winter_fleet.runner.stores import HostStores, RunnerStores
from winter_fleet.runner.throttle.pause import PauseService
from winter_fleet.runner.throttle.release import ReleaseRefusals
from winter_fleet.runner.throttle.settings import ThrottleSettings
from winter_fleet.runner.usage.recorder import UsageRecorder

_log = get_logger("winter_fleet.runner.loop")


def lease_transcript_source(
    owners: HarnessSets, liveness: IReadLeaseLivenessRepository, lease_id: str, session: SessionReference
) -> IHarnessTranscriptSource:
    """The lease's transcript source from its owning set, at the root its latest spawn stamped."""
    stamp = liveness.latest_spawn_settings([lease_id]).get(lease_id)
    return transcript_source_at_root(
        owners.owner(lease_id).registry, session, stamp.transcripts_root if stamp else None
    )


def transcript_source_at_root(
    registry: IHarnessRegistry, session: SessionReference, root: str | None
) -> IHarnessTranscriptSource:
    return registry.transcript_source(session.harness_id).at_root(root)


@domain_model
@dataclass(frozen=True)
class LoopConfig:
    """The reconciliation loop's static configuration."""

    #: The configured name every registration declares — a label, never this runner's identity.
    runner_name: str
    #: The hub-minted id the host file configures: the runner its store is bound to and its token must resolve to.
    runner_id: str
    #: Revision of the runner settings snapshot held by this pass.
    runner_settings_revision: int | None = None
    #: Revision of the host settings snapshot held by this pass, beside the runner's.
    host_settings_revision: int | None = None
    #: This runner's own browser-reachable base URL; empty registers no
    #: federation identity.
    public_url: str = ""
    #: The redirect URI(s) this runner presents to the hub's IdP authorize endpoint (#95).
    redirect_uris: tuple[str, ...] = ()
    node_defaults: RunnerNodeDefaults = field(default_factory=RunnerNodeDefaults)
    #: The runner's own local-API base URL, handed to a spawned worker as
    #: ``WR_WORKER_URL`` so its heartbeat hook posts back.
    local_api_url: str = "http://127.0.0.1:8431"
    #: The operator's override of the baked-in preamble for this context.
    #: Empty means unset; a later settings snapshot can rebuild the context.
    runner_prompt: str = ""
    #: Node NAMES this runner imposes a human gate on — matched across all graphs and read
    #: at context build from the pass settings snapshot.
    gates: tuple[str, ...] = ()
    #: The projects this runner serves, by id or slug, declared at every registration; ``None`` declares
    #: none, so the hub keeps the declaration it holds. Read at context build, like :attr:`gates`.
    projects: tuple[str, ...] | None = None
    #: The same declaration by workspace and agent count, sent beside :attr:`projects` at every registration.
    bindings: tuple[BindingDeclaration, ...] | None = None
    #: The agents the runner runs at once, shared by every binding; ``0`` runs none and registers none.
    agents: int = 0
    #: The slug of the declared subscription the runner spends; ``None`` names none.
    subscription: str | None = None
    #: The runner's own mark, declared at every registration.
    mark: MarkSetting = field(default_factory=MarkSetting)
    #: Whether the registration declares the host's subscriptions — false on a registered host, which reports them.
    declares_subscriptions: bool = True
    #: The throttles the runner's gate asks, ``None`` when it configures none.
    throttle: ThrottleSettings | None = None
    #: The host's local zone, in which the schedule lever reads the wall clock.
    host_zone: tzinfo = UTC
    #: The directory the per-lease harness-stdout files live in; empty means
    #: no redirect. A worker's envelope survives the process there for later read-back.
    worker_stdout_dir: str = ""
    #: How long (days) a worker's captured stdout/stderr survive after being written, before
    #: the periodic `Retention` sweep prunes them — unrelated to release, which
    #: leaves them in place.
    worker_stdout_retention_days: int = 14
    #: The ``[retention]`` windows, in days, the periodic sweep prunes each store lane past.
    outbound_retention_days: int = DEFAULT_OUTBOUND_RETENTION_DAYS
    heartbeat_retention_days: int = DEFAULT_HEARTBEAT_RETENTION_DAYS
    execution_observation_retention_days: int = DEFAULT_EXECUTION_OBSERVATION_RETENTION_DAYS
    usage_sample_retention_days: int = DEFAULT_USAGE_SAMPLE_RETENTION_DAYS
    credential_renewal_retention_days: int = DEFAULT_CREDENTIAL_RENEWAL_RETENTION_DAYS
    shutdown_drain_seconds: float = DEFAULT_SHUTDOWN_DRAIN_SECONDS
    #: How long a lease may stay silent before reap counts its worker as hung.
    hung_after_seconds: int = DEFAULT_HUNG_AFTER_SECONDS
    #: How long a live worker may go without progress before the one warning.
    no_progress_after_seconds: int = DEFAULT_NO_PROGRESS_AFTER_SECONDS
    #: The per-chunk spend cap; ``None`` means no cap.
    chunk_cap_usd: float | None = None
    #: The runner-wide spend ceiling; ``None`` means no ceiling.
    runner_ceiling_usd: float | None = None
    #: The runner ceiling's rolling window in hours; unused while the ceiling is ``None``.
    runner_ceiling_window_hours: float = 24.0
    #: The session-context warn line; ``None`` disables the lane, reading no transcript at all.
    context_warn_tokens: int | None = None
    #: The context sample step's per-lease cadence in seconds; unused while the lane is off.
    context_sample_interval_seconds: int = 60
    #: How long a judgement elicitation may go, from its first launch, before it is relaunched or given up.
    judgement_verdict_stale_after_seconds: int = 900
    #: A provider overload's first wait, the ceiling its doubling stops at, and the streak that falls through.
    overload_backoff_base_seconds: int = DEFAULT_OVERLOAD_BACKOFF_BASE_SECONDS
    overload_backoff_cap_seconds: int = DEFAULT_OVERLOAD_BACKOFF_CAP_SECONDS
    overload_attempts: int = DEFAULT_OVERLOAD_ATTEMPTS
    #: How long a fresh spawn waits for its session id before the launch fails.
    harness_identity_timeout_seconds: float = declared_identity_timeout_seconds()
    #: This runner's runtime directory (``RunnerConfig.root``), absolute; empty means
    #: unresolved, and readers compose nothing from it rather than guessing.
    runner_dir: str = ""
    #: The directory a detached judgement elicitation's reply file lands in.
    #: Load-bearing, unlike ``worker_stdout_dir`` — always resolved to a real path by
    #: composition, never the empty-disables convention.
    elicitation_output_dir: str = ""
    #: The transcript outbound lane's own switch (``[transcripts] ship``); off
    #: by default — the pump enqueues no delta while this is ``False``.
    transcripts_ship: bool = False
    #: The lane's byte-ceiling overrides (``[transcripts]``); ``None`` keeps
    #: `winter_fleet.runner.transcripts.caps`'s own defaults, which own the values.
    transcript_record_max_bytes: int | None = None
    transcript_chunk_max_bytes: int | None = None
    #: This runner's selection policy over the peeked ready queue (``[queue] strict``);
    #: off by default reaches past a marked head for the first unmarked
    #: entry, ``True`` holds at a marked head and yields no entry instead.
    queue_strict: bool = False
    #: Platform tracing runs on this runner, so every worker invocation carries its step's trace context.
    platform_tracing: bool = False
    #: ``[tracing] worker_programs`` is on too, so every worker invocation is pointed at the runner's receiver.
    worker_program_tracing: bool = False

    @property
    def bound_workspace_ids(self) -> tuple[str, ...]:
        """Each workspace :attr:`bindings` names, in binding order; none without a declaration."""
        return bound_workspace_ids(self.bindings)


def bound_workspace_ids(bindings: tuple[BindingDeclaration, ...] | None) -> tuple[str, ...]:
    """Each workspace ``bindings`` name, in binding order."""
    return tuple(dict.fromkeys(binding.workspace_id for binding in bindings or ()))


@domain_model
@dataclass(frozen=True)
class ResolvedSubscription:
    """One declared subscription as the loop reads it. ``provider`` rides along because the registration push
    reads it, though no view reaches it yet."""

    slug: str
    name: str
    provider: str
    sample_interval_seconds: int
    unconfirmed_grace_seconds: int
    assumed_reset_seconds: int


@dataclass(frozen=True)
class LoopContext:
    """The loop driver's bundle — every step's narrow context is satisfied by it, never module-global."""

    stores: RunnerStores
    #: The host-scoped stores — the tables that belong to this host, not the runner ``stores`` is bound to.
    host_stores: HostStores
    clock: IClock
    hub: IHubClient
    #: Who this runner is at its hub; it holds ``None`` until the first successful registration.
    identity: RunnerIdentityHolder
    #: The ungated identity read the tick's identity check asks — the one hub call ``hub`` does not gate.
    token_identity: ITokenIdentityReader
    #: Whether the token is verified to resolve to the configured runner; ``hub`` forwards only while it is.
    identity_verdict: IdentityVerdictHolder
    #: The token ``hub`` and ``token_identity`` present; the identity check re-reads it while refusing.
    hub_token: HubTokenHolder
    #: This tick's (or, standalone, this step's own) chunk-status read seam —
    #: see :mod:`winter_fleet.runner.hub.chunk_status_cache`.
    chunk_views: IChunkViews
    #: The host's workspaces; a lease reaches its own through the workspace its binding row names.
    workspaces: IWorkspaces
    process: IProcessProbe
    worktree_git: IWorktreeGit
    config: LoopConfig
    worker_files: IWorkerStdoutFiles
    elicitation_files: IElicitationFiles
    shell_runs: ShellRuns
    #: The per-lease scratch directory (`WR_TMPDIR`), removed at lease closure.
    worker_scratch: IWorkerScratchDirs
    usage: UsageRecorder
    sessions: SessionResolver
    #: The fresh-mint owner selector over the acceptable harness set; a resume never reaches it.
    harness_selector: HarnessSelector
    env_release: EnvironmentRelease
    #: Required; every recorded session's owner resolves through it, with no single-harness fallback.
    harnesses: IHarnessRegistry
    #: The local pause brake over this runner's pause store, publishing what it engages.
    pause: PauseService
    #: The mark each registration declares, and the icon sent when the hub asks for it.
    marks: MarkReports
    #: The check-runner seam — ``None`` when not wired, so a node with no
    #: ``checks:`` still ticks; a node that declares ``checks:`` needs it.
    check_runner: ICheckRunner | None = None
    #: The release offers the hub refused, so a declining gate does not re-ask every tick.
    release_refusals: ReleaseRefusals = field(default_factory=ReleaseRefusals)
    missing_chunk_cursor: MissingChunkCursor = field(default_factory=MissingChunkCursor)
    drain_cursor: DrainCursor = field(default_factory=DrainCursor)
    #: Coarse "any transcript source wired" flag; a read still resolves per-owner via ``transcript_source_for``.
    transcripts_wired: bool = False
    #: The SSE publish seam, typed against the Protocol
    #: (``bzh:dependency-inversion``); ``None`` on ``winter-fleet runner tick``, a no-op there.
    events: IRunnerEventPublisher | None = None
    #: Every provider subscription this runner declares — what registration reports and the floor reads.
    subscriptions: tuple[ResolvedSubscription, ...] = ()
    #: Opens the tick's root and step spans — the no-op on a standalone ``winter-fleet runner tick``.
    tracer: IPlatformTracer = field(default_factory=NoopPlatformTracer)
    #: This runner's flags as they stand — its own resolved answer with its hub's ``fleet`` answer applied, which the
    #: tick's identity check refreshes. The default holds an empty registry's answer.
    flags: FlagsHolder = field(default_factory=lambda: FlagsHolder(resolve_flags(FlagRegistry(), "runner", {}).flags))
    #: The seed registration runs once the identity is recorded; ``None`` on a runner composed over no file entry.
    settings_seed: ISeedRunnerSettings | None = None
    #: The hub's version and window, as the latest registration reply answered them.
    hub_version: HubVersionHolder = field(default_factory=HubVersionHolder)
    #: This tick's capability memo (``tick()`` wires it); ``None`` rebuilds it per read.
    capabilities: TickCapabilities | None = None
    #: The loop's own cross-tick harness-version cache — unlike ``capabilities`` above, never rebound per tick.
    harness_versions: HarnessVersionCache | None = None
    #: The loop's own cross-tick harness-health cache — mirrors ``harness_versions`` above.
    harness_health: HarnessHealthCache | None = None
    #: The loop's own cross-tick retention-pass floor — mirrors ``harness_versions`` above.
    #: ``None`` (a one-shot tick) has no memory to gate on, so every pass runs.
    retention_passes: RetentionPasses | None = None
    #: In-memory owners of launched invocations; absent on isolated loop callers.
    harness_sets: HarnessSets | None = None

    @property
    def free_environments(self) -> IWorkspaceFreeEnvironment:
        """The free-environment hint FILL reads before it peeks."""
        return FreeEnvironments(self.workspaces, self.host_stores.runner_audit)

    def capability_snapshot(self) -> tuple[HarnessCapability, ...]:
        """This runner's capabilities as the registration push and the matched fleet peek
        both carry them — served from this tick's memo when ``tick()`` wired one, since
        building one probes every bound harness binary."""
        if self.capabilities is not None:
            return self.capabilities.get()
        return capability_snapshot(self.harnesses, self.harness_versions, self.harness_health)

    def transcript_source_for(self, session: SessionReference) -> IHarnessTranscriptSource:
        """Resolve an existing session's transcript source from its recorded owner — same
        raise/guard contract as the registry's role accessors."""
        registry = self.harness_sets.current.registry if self.harness_sets is not None else self.harnesses
        return registry.transcript_source(session.harness_id)

    def invocation_transcript_source(
        self, session: SessionReference, lease_id: str, generation: int
    ) -> IHarnessTranscriptSource:
        """Resolve a live segment from its invocation, or the composed set after restart."""
        stamp = self.stores.liveness.spawn_settings(lease_id, generation)
        return self.invocation_transcript_source_at_root(
            session, lease_id, generation, stamp.transcripts_root if stamp else None
        )

    def invocation_transcript_source_at_root(
        self, session: SessionReference, lease_id: str, generation: int, root: str | None
    ) -> IHarnessTranscriptSource:
        """:meth:`invocation_transcript_source` with the generation's recorded root already read."""
        return transcript_source_at_root(self._owner_registry(lease_id, generation), session, root)

    def harnesses_for_lease(self, lease_id: str) -> IHarnessRegistry:
        return self._owner_registry(lease_id)

    def harnesses_for_judge(self, lease_id: str) -> IHarnessRegistry:
        return self._owner_registry(lease_id, judge=True)

    def execution_observation_harnesses(self, lease_id: str, generation: int) -> IHarnessExecutionObservationRegistry:
        return self._owner_registry(lease_id, generation)

    def _owner_registry(self, lease_id: str, generation: int | None = None, *, judge: bool = False) -> IHarnessRegistry:
        if self.harness_sets is None:
            return self.harnesses
        return self.harness_sets.owner(lease_id, generation, judge=judge).registry

    def lease_transcript_source(self, lease_id: str, session: SessionReference) -> IHarnessTranscriptSource:
        if self.harness_sets is not None:
            return lease_transcript_source(self.harness_sets, self.stores.liveness, lease_id, session)
        stamp = self.stores.liveness.latest_spawn_settings([lease_id]).get(lease_id)
        return self.lease_transcript_source_at_root(lease_id, session, stamp.transcripts_root if stamp else None)

    def lease_transcript_source_at_root(
        self, lease_id: str, session: SessionReference, root: str | None
    ) -> IHarnessTranscriptSource:
        return transcript_source_at_root(self.harnesses_for_lease(lease_id), session, root)

    def resolve_boundary_start(
        self, session: SessionReference, workdir: str | None, workspace_id: str | None, *, lease_id: str | None = None
    ) -> tuple[str | None, bool]:
        """``(start_position, start_unreadable)`` for a boundary about to open on ``session`` —
        the current transcript tail, or ``(None, True)`` when the source is unresolvable or the
        read fails; never conflate that with ``(None, False)``, a fresh session's own beginning
        sentinel. Shared by every resume/judge/nudge boundary opener, so a
        transient read failure on any of them is durably distinguishable from a fresh spawn.
        The tail is read in the spawn cwd of ``workspace_id``, the workspace the lease's binding names."""
        spawn_cwd = SpawnCwd(self.workspaces.spawn_root(workspace_id), workdir).path
        try:
            source = (
                self.lease_transcript_source(lease_id, session) if lease_id else self.transcript_source_for(session)
            )
        except (UnknownHarnessError, UnavailableHarnessError) as exc:
            _log.info(
                "invocation boundary tail read blocked by unavailable harness transcript source",
                harness_id=session.harness_id,
                detail=str(exc),
            )
            return None, True
        position = source.tail_position(session.session_id, spawn_cwd=spawn_cwd)
        if position is None:
            return None, True
        return position.token, False


if TYPE_CHECKING:
    from winter_fleet.runner.hub.outbound import CompletionContext, OutboundContext
    from winter_fleet.runner.lifecycle.advance import AdvanceContext
    from winter_fleet.runner.lifecycle.attempt import AttemptContext
    from winter_fleet.runner.lifecycle.binding_recovery import MismatchContext, RecoveryContext
    from winter_fleet.runner.lifecycle.claim import ClaimContext
    from winter_fleet.runner.lifecycle.dormant import DormantContext
    from winter_fleet.runner.lifecycle.drain import DrainContext
    from winter_fleet.runner.lifecycle.execution_observation import ExecutionObservationContext
    from winter_fleet.runner.lifecycle.fill import FillContext
    from winter_fleet.runner.lifecycle.held_binding_completion import HeldBindingCompletionContext
    from winter_fleet.runner.lifecycle.held_chunk import HeldChunkContext
    from winter_fleet.runner.lifecycle.identity_check import IdentityCheckContext
    from winter_fleet.runner.lifecycle.judgement.git_commits import GitCommitsContext
    from winter_fleet.runner.lifecycle.judgement.judgement import JudgementContext
    from winter_fleet.runner.lifecycle.orphan import OrphanContext
    from winter_fleet.runner.lifecycle.ownership_reconcile import OwnershipReconcileContext
    from winter_fleet.runner.lifecycle.reap import ReapContext
    from winter_fleet.runner.lifecycle.registration import RegistrationContext
    from winter_fleet.runner.lifecycle.restart_resume import RestartResumeContext
    from winter_fleet.runner.lifecycle.retention import RetentionContext
    from winter_fleet.runner.lifecycle.shell_recovery import ShellRecoveryContext
    from winter_fleet.runner.lifecycle.shell_run import ShellContext
    from winter_fleet.runner.lifecycle.shell_runs import ShellRunContext
    from winter_fleet.runner.lifecycle.spawn import SpawnContext
    from winter_fleet.runner.lifecycle.usage_limit import UsageLimitContext
    from winter_fleet.runner.throttle.gate import GateContext
    from winter_fleet.runner.throttle.overload import OverloadContext
    from winter_fleet.runner.throttle.release import ReleaseContext
    from winter_fleet.runner.throttle.spend_ceiling import SpendCeilingContext
    from winter_fleet.runner.transcripts.transcript_backfill import TranscriptBackfillContext
    from winter_fleet.runner.transcripts.transcript_drain import TranscriptDrainContext
    from winter_fleet.runner.transcripts.transcript_pump import TranscriptPumpContext
    from winter_fleet.runner.usage.context_sample import ContextSampleContext

    _outbound_conforms: type[OutboundContext] = LoopContext
    _completion_conforms: type[CompletionContext] = LoopContext

    _transcript_pump_conforms: type[TranscriptPumpContext] = LoopContext

    _transcript_drain_conforms: type[TranscriptDrainContext] = LoopContext

    _transcript_backfill_conforms: type[TranscriptBackfillContext] = LoopContext

    _git_commits_conforms: type[GitCommitsContext] = LoopContext

    _overload_conforms: type[OverloadContext] = LoopContext

    _gate_conforms: type[GateContext] = LoopContext

    _release_conforms: type[ReleaseContext] = LoopContext

    _spawn_conforms: type[SpawnContext] = LoopContext
    _shell_recovery_conforms: type[ShellRecoveryContext] = LoopContext
    _shell_conforms: type[ShellContext] = LoopContext
    _shell_run_conforms: type[ShellRunContext] = LoopContext

    _attempt_conforms: type[AttemptContext] = LoopContext

    _binding_recovery_conforms: type[RecoveryContext] = LoopContext
    _mismatch_conforms: type[MismatchContext] = LoopContext

    _orphan_conforms: type[OrphanContext] = LoopContext

    _held_chunk_conforms: type[HeldChunkContext] = LoopContext

    _drain_conforms: type[DrainContext] = LoopContext

    _claim_conforms: type[ClaimContext] = LoopContext

    _fill_conforms: type[FillContext] = LoopContext

    _held_binding_completion_conforms: type[HeldBindingCompletionContext] = LoopContext

    _usage_limit_conforms: type[UsageLimitContext] = LoopContext

    _dormant_conforms: type[DormantContext] = LoopContext

    _restart_resume_conforms: type[RestartResumeContext] = LoopContext

    _judgement_conforms: type[JudgementContext] = LoopContext

    _registration_conforms: type[RegistrationContext] = LoopContext

    _identity_check_conforms: type[IdentityCheckContext] = LoopContext

    _reap_conforms: type[ReapContext] = LoopContext

    _spend_ceiling_conforms: type[SpendCeilingContext] = LoopContext

    _retention_conforms: type[RetentionContext] = LoopContext

    _context_sample_conforms: type[ContextSampleContext] = LoopContext

    _execution_observation_conforms: type[ExecutionObservationContext] = LoopContext

    _advance_conforms: type[AdvanceContext] = LoopContext

    _ownership_reconcile_conforms: type[OwnershipReconcileContext] = LoopContext
