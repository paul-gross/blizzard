"""Putting a worker process behind a lease — the fresh spawn, and what a resume re-supplies."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from winter_fleet.foundation.crash import crashpoint
from winter_fleet.foundation.ids import Id, IdPrefix
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.platform_tracing.tracer import IPlatformTracer
from winter_fleet.foundation.roles import domain_model
from winter_fleet.foundation.trace_ids import step_traceparent
from winter_fleet.runner.auth.tokens import IWriteTokenRepository
from winter_fleet.runner.environments.provider import AcquiredEnvironment, target_naming
from winter_fleet.runner.environments.repository import EnvBinding, IReadEnvironmentRepository
from winter_fleet.runner.environments.workspaces import IWorkspaceAcquisition
from winter_fleet.runner.harness.adapter import (
    HarnessSpawnError,
    HarnessVersionChangedError,
    IHarnessWorkerLifecycle,
    WorkerIdentityError,
    WorkerPreamble,
)
from winter_fleet.runner.harness.capability_snapshot import HarnessVersionCache, default_harness_id
from winter_fleet.runner.harness.harness_set import IInvocationHarnesses, IOwnedHarnessSet, WorkerInvocation
from winter_fleet.runner.harness.health_cache import HarnessHealthCache
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.harness.preamble import Preamble
from winter_fleet.runner.harness.registry import IHarnessKnownRegistry, UnavailableHarnessError, UnknownHarnessError
from winter_fleet.runner.harness.spawn_cwd import SpawnCwd
from winter_fleet.runner.harness.transcript import IHarnessTranscriptSource
from winter_fleet.runner.hub.chunk_status_cache import IChunkViews
from winter_fleet.runner.hub.client import HubClientError, IHubClient
from winter_fleet.runner.hub.flags import FlagsHolder
from winter_fleet.runner.hub.identity import ICurrentRunnerIdentity
from winter_fleet.runner.hub.outbound import OutboundFacts
from winter_fleet.runner.leases.asks import IWriteAskRepository
from winter_fleet.runner.leases.elicitation import IWriteElicitationRepository
from winter_fleet.runner.leases.escalations import IReadEscalationRepository
from winter_fleet.runner.leases.lease_auth import LeaseToken
from winter_fleet.runner.leases.liveness import IWriteLeaseLivenessRepository
from winter_fleet.runner.leases.model import Lease, NewLease, NewMint, WorkRefStamp
from winter_fleet.runner.leases.record import IWriteLeaseRecordRepository
from winter_fleet.runner.leases.resume_intent import IWriteLeaseResumeIntentRepository
from winter_fleet.runner.leases.session import IWriteLeaseSessionRepository
from winter_fleet.runner.leases.worker_stdout import IWorkerStdoutFiles
from winter_fleet.runner.lifecycle.artifacts import IWriteGraphArtifactRepository, PinnedGraphArtifact
from winter_fleet.runner.lifecycle.env_release import EnvironmentRelease
from winter_fleet.runner.lifecycle.guarded_env_release import GuardedReleaseAudit
from winter_fleet.runner.lifecycle.judgement.elicitation_files import IElicitationFiles
from winter_fleet.runner.lifecycle.model import (
    CarriedOwnerMove,
    MintOwnerSource,
    SpawnHold,
    carried_owner_move,
    escalation_mint_admitted,
    mint_owner_source,
    next_lease_epoch,
    resolved_retries_max,
    spawn_hold,
)
from winter_fleet.runner.lifecycle.node_defaults import RunnerNodeDefaults
from winter_fleet.runner.lifecycle.orphan import OrphanContext, OrphanHarnesses, OrphanStores
from winter_fleet.runner.lifecycle.registration import registered_runner_id
from winter_fleet.runner.lifecycle.route_binding import holds_route
from winter_fleet.runner.lifecycle.session import HarnessSelector, ResumedSession, SessionResolver, SkippedHarness
from winter_fleet.runner.lifecycle.shell_runs import ShellRunContext
from winter_fleet.runner.node_steps.chunk_state import ChunkState
from winter_fleet.runner.node_steps.envelope import Envelope
from winter_fleet.runner.process.probe import IProcessProbe
from winter_fleet.runner.process.worker_scratch import IWorkerScratchDirs, ScratchOwnershipMismatchError
from winter_fleet.runner.throttle.gate import (
    GateConfig,
    GateContext,
    GateHostStores,
    GateStores,
    GateVerdict,
    StartKind,
    ThrottleGate,
)
from winter_fleet.runner.throttle.pause import IWritePauseRepository, RunnerBrakes
from winter_fleet.runner.transactions import IRunnerUnits, runner_lock
from winter_fleet.runner.transcripts.invocation_boundaries import (
    IWriteInvocationBoundaryRepository,
    spawn_boundary_kind,
)
from winter_fleet.runner.transcripts.transcript_pump import (
    TranscriptPumpConfig,
    TranscriptPumpContext,
    TranscriptPumpStores,
)

_log = get_logger("winter_fleet.runner.loop")

# The lease-mint -> spawn -> record window is the orphan-lease window REAP must absorb.
_CP_AFTER_MINT = crashpoint("spawn.after-lease-mint.before-spawn", "lease minted; worker not spawned")
# The transcript invocation boundary: a genuinely new pre-launch write.
_CP_AFTER_BOUNDARY = crashpoint(
    "spawn.after-boundary-record.before-spawn", "spawn invocation boundary durable; worker not yet launched"
)
# The two-phase spawn's three windows, each bracketing a durable write.
_CP_AFTER_LAUNCH = crashpoint(
    "spawn.after-launch.before-provisional-record", "worker process launched; provisional ownership not yet durable"
)
_CP_AFTER_PROVISIONAL = crashpoint(
    "spawn.after-provisional-record.before-identity", "provisional ownership durable; identity not yet known"
)
_CP_AFTER_IDENTITY = crashpoint(
    "spawn.after-identity.before-session-record", "identity known; authoritative session not yet durable"
)
_CP_AFTER_SPAWN = crashpoint("spawn.after-spawn", "worker spawned; pid recorded")


class LaunchVersionRefusedError(RuntimeError):
    """A changed harness version refused a launch and its one relaunch on the version just observed. Not a
    :class:`HarnessSpawnError`, so no spawn-failure path spends a retry on it: each launch site escalates its own
    lease (:meth:`winter_fleet.runner.lifecycle.attempt.Attempt.escalate_harness_version_refused`)."""

    def __init__(self, harness_id: str, refusal: str) -> None:
        super().__init__(refusal)
        self.harness_id = harness_id
        #: The adapter's refusal, naming the version the harness reported.
        self.refusal = refusal


@domain_model
@dataclass(frozen=True)
class Environments:
    """A chunk's held env bindings, as the spawn primitives want them."""

    bindings: list[EnvBinding]

    @property
    def acquired(self) -> list[AcquiredEnvironment]:
        return [AcquiredEnvironment(environment_id=b.environment_id, workdir=b.workdir) for b in self.bindings]


@domain_model
@dataclass(frozen=True)
class MintedLease:
    """A lease recorded and announced to the hub, with no worker behind it yet."""

    lease_id: str
    epoch: int
    token: str
    model: str | None
    effort: str | None
    compaction_window: str | None


class SpawnStores(TranscriptPumpStores, GateStores, OrphanStores, Protocol):
    @property
    def environments(self) -> IReadEnvironmentRepository: ...
    @property
    def lease_record(self) -> IWriteLeaseRecordRepository: ...
    @property
    def liveness(self) -> IWriteLeaseLivenessRepository: ...
    @property
    def resume_intent(self) -> IWriteLeaseResumeIntentRepository: ...
    @property
    def session(self) -> IWriteLeaseSessionRepository: ...
    @property
    def asks(self) -> IWriteAskRepository: ...
    @property
    def elicitations(self) -> IWriteElicitationRepository: ...
    @property
    def escalations(self) -> IReadEscalationRepository: ...
    @property
    def invocation_boundaries(self) -> IWriteInvocationBoundaryRepository: ...
    @property
    def pause(self) -> IWritePauseRepository: ...
    @property
    def tokens(self) -> IWriteTokenRepository: ...
    @property
    def transactions(self) -> IRunnerUnits: ...


class SpawnHostStores(GateHostStores, Protocol):
    """The host-scoped stores a spawn reads and writes."""

    @property
    def graph_artifacts(self) -> IWriteGraphArtifactRepository: ...
    @property
    def runner_audit(self) -> GuardedReleaseAudit: ...


class SpawnConfig(TranscriptPumpConfig, GateConfig, Protocol):
    @property
    def runner_settings_revision(self) -> int | None: ...
    @property
    def host_settings_revision(self) -> int | None: ...
    @property
    def node_defaults(self) -> RunnerNodeDefaults: ...
    @property
    def harness_identity_timeout_seconds(self) -> float: ...
    @property
    def local_api_url(self) -> str: ...
    @property
    def platform_tracing(self) -> bool: ...
    @property
    def runner_dir(self) -> str: ...
    @property
    def runner_name(self) -> str: ...
    @property
    def runner_prompt(self) -> str: ...
    @property
    def worker_program_tracing(self) -> bool: ...


class SpawnHarnesses(OrphanHarnesses, IHarnessKnownRegistry, Protocol):
    """What spawning reads of the registry: orphan's slices plus the known ids that bind the default owner."""


class SpawnContext(TranscriptPumpContext, GateContext, OrphanContext, ShellRunContext, Protocol):
    """What a spawn and an attempt read."""

    @property
    def workspaces(self) -> IWorkspaceAcquisition: ...
    @property
    def process(self) -> IProcessProbe: ...
    @property
    def worker_files(self) -> IWorkerStdoutFiles: ...
    @property
    def worker_scratch(self) -> IWorkerScratchDirs: ...
    @property
    def elicitation_files(self) -> IElicitationFiles: ...
    @property
    def stores(self) -> SpawnStores: ...
    @property
    def host_stores(self) -> SpawnHostStores: ...
    @property
    def config(self) -> SpawnConfig: ...
    @property
    def chunk_views(self) -> IChunkViews: ...
    @property
    def env_release(self) -> EnvironmentRelease: ...
    @property
    def harness_selector(self) -> HarnessSelector: ...
    @property
    def harness_sets(self) -> IInvocationHarnesses | None: ...
    @property
    def flags(self) -> FlagsHolder: ...
    def lease_transcript_source(self, lease_id: str, session: SessionReference) -> IHarnessTranscriptSource: ...
    @property
    def harnesses(self) -> SpawnHarnesses: ...
    @property
    def harness_versions(self) -> HarnessVersionCache | None: ...
    @property
    def harness_health(self) -> HarnessHealthCache | None: ...
    @property
    def hub(self) -> IHubClient: ...
    @property
    def identity(self) -> ICurrentRunnerIdentity: ...
    @property
    def sessions(self) -> SessionResolver: ...
    @property
    def tracer(self) -> IPlatformTracer: ...
    def resolve_boundary_start(
        self, session: SessionReference, workdir: str | None, workspace_id: str | None, *, lease_id: str | None = None
    ) -> tuple[str | None, bool]: ...


class SuppressionCause(StrEnum):
    """Why a start was suppressed."""

    BRAKED = "braked"
    CHUNK_PAUSED = "chunk-paused"
    DECLINED = "declined"


@domain_model
@dataclass(frozen=True)
class Suppression:
    """A suppressed start's cause, and the gate's verdict when the gate declined it."""

    cause: SuppressionCause
    verdict: GateVerdict | None = None


@dataclass(frozen=True)
class Spawner:
    """Every path that puts a worker process behind a lease: the fresh, fresh-epoch spawn, and
    the per-lease identity a resume or a judgement re-supplies.

    The runner's brakes, the chunk's own pause, its unreadable status and the throttle gate are checked here,
    before any mutation — so a suppressed start writes no fact, kills no pid and mints no lease."""

    ctx: SpawnContext

    def route_matches(self, chunk_id: str, environments: Sequence[AcquiredEnvironment]) -> bool:
        """A continued launch needs the full binding named by the current route."""
        return self._matching_route(chunk_id, environments) is not None

    def _matching_route(self, chunk_id: str, environments: Sequence[AcquiredEnvironment]) -> ChunkState | None:
        try:
            view = self.ctx.chunk_views.get(chunk_id)
        except HubClientError:
            return None
        bindings = self.ctx.stores.environments.bindings_for_chunk(chunk_id)
        runner_id = registered_runner_id(self.ctx.identity)
        matches = (
            runner_id is not None
            and view.route_runner_id == runner_id
            and holds_route(view, bindings)
            and view.route_environment_ids is not None
            and {environment.environment_id for environment in environments} == set(view.route_environment_ids)
        )
        return view if matches else None

    def brakes(self) -> RunnerBrakes:
        """This runner's two brakes, read together."""
        pause = self.ctx.stores.pause
        return RunnerBrakes(local=pause.local_paused(), hub=pause.hub_paused())

    def suppressed(
        self,
        *,
        start: StartKind,
        via: str,
        chunk_id: str,
        lease_id: str | None = None,
        brakes: RunnerBrakes | None = None,
    ) -> bool:
        """True — and logged once — when :meth:`suppression` finds a cause.

        Which call sites must consult it, each naming its ``start``, is held mechanically by
        ``tests/guards/test_spawn_suppressed_registry.py``, not by an enumeration to recount by hand."""
        return self.suppression(start=start, via=via, chunk_id=chunk_id, lease_id=lease_id, brakes=brakes) is not None

    def suppression(
        self,
        *,
        start: StartKind,
        via: str,
        chunk_id: str,
        lease_id: str | None = None,
        brakes: RunnerBrakes | None = None,
    ) -> Suppression | None:
        """Why this start may not run — logged once — or ``None``: the runner's brakes (``brakes``, if already read),
        then the chunk's own pause, then the throttle gate, which an escalation never asks."""
        if not (brakes if brakes is not None else self.brakes()).starts_processes:
            self._log_suppressed("spawn suppressed — locally paused", via, chunk_id, lease_id)
            return Suppression(SuppressionCause.BRAKED)
        try:
            view = self.ctx.chunk_views.get(chunk_id)
        except HubClientError:
            # Unreadable reads as not held — PULL parks the lease on the next tick that reads the pause.
            view = None
        hold = spawn_hold(view) if view is not None else None
        if view is not None and hold is SpawnHold.PAUSED:
            self._log_suppressed("spawn suppressed — chunk paused", via, chunk_id, lease_id)
            return Suppression(SuppressionCause.CHUNK_PAUSED)
        if view is not None and hold is SpawnHold.STATUS_UNRECOGNIZED:
            _log.warning(
                "spawn suppressed — chunk status not recognized",
                runner_name=self.ctx.config.runner_name,
                via=via,
                chunk_id=chunk_id,
                lease_id=lease_id,
                status=str(view.status),
            )
            return Suppression(SuppressionCause.CHUNK_PAUSED)
        if start in (StartKind.ESCALATION, StartKind.SHELL):
            return None
        gate = ThrottleGate(self.ctx)
        # A continuation answers to the floor alone, so no lever is read for it.
        verdict = gate.floor_verdict() if start is StartKind.CONTINUATION else gate.verdict()
        if verdict.admits(start):
            return None
        self._log_suppressed("spawn suppressed — throttle declining", via, chunk_id, lease_id)
        return Suppression(SuppressionCause.DECLINED, verdict)

    def _log_suppressed(self, event: str, via: str, chunk_id: str, lease_id: str | None) -> None:
        _log.info(
            event,
            runner_name=self.ctx.config.runner_name,
            via=via,
            chunk_id=chunk_id,
            lease_id=lease_id,
        )

    def spawn(
        self,
        chunk_id: str,
        envelope: Envelope,
        environments: list[AcquiredEnvironment],
        *,
        via: str,
        resume_from: SessionReference | None = None,
        harness_id: str | None = None,
    ) -> None:
        """Mint a fresh-epoch lease and spawn a headless worker for a node-step.

        Always its caller's final statement, with no post-spawn logic after it — that is what
        lets the brake stay a silent ``None`` return no caller can misread as "spawn failed".
        The sole funnel into the resolved owner's ``.spawn``, so a re-spawn joins its pool."""
        if envelope.node.mode == "shell":
            if self.suppressed(start=StartKind.SHELL, via=via, chunk_id=chunk_id):
                return
            view = self._matching_route(chunk_id, environments)
            if view is None or not view.route_id:
                return
            self._mint(
                chunk_id, envelope, resume=None, harness_id=None, at=self.ctx.clock.now(), shell_route_id=view.route_id
            )
            return
        if self.suppressed(start=StartKind.STEP, via=via, chunk_id=chunk_id):
            return
        # A retry (`Attempt.requeue`) or a recovery mints under its own prior owner — not a selection
        # candidate. Every other fresh mint, a rotated pool's replacement included, reaches the selector
        # or its no-set fallback.
        owners = self.ctx.harness_sets
        source = mint_owner_source(resume_from, harness_id, envelope.node)
        if source is MintOwnerSource.RESUME and resume_from is not None:
            owner = resume_from.harness_id
        elif source is MintOwnerSource.EXPLICIT and harness_id is not None:
            owner = harness_id
        elif source is MintOwnerSource.SELECT:
            selection = self.ctx.harness_selector.select(envelope.node)
            if selection.harness_id is None:
                self.escalate_no_acceptable_harness(
                    chunk_id,
                    envelope,
                    attempted=envelope.node.session_harnesses,
                    skipped=selection.skipped,
                    via=via,
                )
                return
            owner = selection.harness_id
        else:
            # Same registry-order default `capability_snapshot` advertises;
            # `None` (a no-bindings registry) resolves below like any unresolvable owner.
            owner = default_harness_id(self.ctx.harnesses) or ""
        # Resolve before minting: an owner this runner cannot serve must block its resume,
        # not leave a lease another harness could later adopt. Logged, not raised, so this blocks only this spawn.
        harness = self._resolve_harness(owner, via=via)
        if harness is None:
            return
        now = self.ctx.clock.now()
        resumed = self.ctx.sessions.resumption(resume_from)
        lease = self._mint(chunk_id, envelope, resume=resumed, harness_id=owner, at=now)
        _CP_AFTER_MINT.reached()
        workspace_id = self.lease_workspace(chunk_id)
        rendered = self._render(
            chunk_id,
            lease.lease_id,
            environments,
            workspace_id,
            node_name=envelope.node.node_name,
            resume=resumed,
        )
        # The invocation boundary: a fresh spawn opens on the beginning sentinel; a
        # `resume_from` continuation of an EXISTING session is a `resume`, reading its tail.
        kind = spawn_boundary_kind(resumed=resume_from is not None)
        if resume_from is not None:
            workdir = environments[0].workdir if environments else None
            prior_lease_id = resumed.lease.lease_id if resumed is not None and resumed.lease is not None else None
            start_position, start_unreadable = self.ctx.resolve_boundary_start(
                resume_from, workdir, workspace_id, lease_id=prior_lease_id
            )
        else:
            start_position, start_unreadable = None, False
        self.ctx.stores.invocation_boundaries.record_boundary_open(
            lease_id=lease.lease_id,
            chunk_id=chunk_id,
            node_id=envelope.node.node_id,
            epoch=lease.epoch,
            generation=self.generation(lease.lease_id),
            kind=kind,
            start_position=start_position,
            start_unreadable=start_unreadable,
            opened_at=now,
        )
        _CP_AFTER_BOUNDARY.reached()
        # Retain before starting the process: identity discovery can block and the
        # current set may be replaced while the child is still unidentified.
        invocation = WorkerInvocation(lease.lease_id, self.generation(lease.lease_id))
        if owners is not None:
            selected = owners.retain(invocation)
            try:
                harness = selected.registry.lifecycle(owner)
            except BaseException:
                owners.release(invocation)
                raise
        # Observed before the spawn: a hang or raise here costs only this generation's
        # `harness_version` observation, never runs after the worker is already live and unrecorded.
        try:
            settings = harness.launch_settings(
                lease.model, lease.effort, lease.compaction_window, prompt_prefix=rendered.text
            )
            if resumed is not None and resumed.lease is not None:
                prior_id = resumed.lease.lease_id
                origin_owner = owners.worker_for_lease(prior_id) if owners is not None else None
                origin = (
                    origin_owner.registry.lifecycle(owner).launch_settings(
                        lease.model, lease.effort, lease.compaction_window
                    )
                    if origin_owner is not None
                    else None
                )
                liveness = self.ctx.stores.liveness
                stamp = liveness.spawn_settings(prior_id, liveness.lease_generation(prior_id))
                settings = settings.resumed(origin, stamp.transcripts_root if stamp is not None else None)
            settings = settings.for_step(marked=self.ctx.flags.marks_sessions())
            pending, version = self.launching(
                owner,
                harness.observe_version,
                lambda: harness.spawn(
                    envelope,
                    self._worker_preamble(chunk_id, lease, environments, rendered, workspace_id),
                    session_hint=str(uuid.uuid4()),
                    resume_from=resume_from.session_id if resume_from is not None else None,
                    session_settings=settings,
                ),
            )
        except LaunchVersionRefusedError as exc:
            # Nothing launched, and another launch could only be refused again: the minted lease
            # escalates unspent rather than being left for REAP to fail as a retry.
            if owners is not None:
                owners.release(invocation)
            self._escalate_version_refused(lease.lease_id, exc, via=via)
            return
        except ScratchOwnershipMismatchError as exc:
            if owners is not None:
                owners.release(invocation)
            self._escalate_scratch_mismatch(lease.lease_id, exc, via=via)
            return
        except HarnessSpawnError as exc:
            # Surface the launch-time failure then RE-RAISE: nothing was ever
            # launched, but the lease minted above is durable — REAP reaps it (a retry), below.
            if owners is not None:
                owners.release(invocation)
            OutboundFacts(self.ctx).command_failed(
                chunk_id=chunk_id,
                lease_id=lease.lease_id,
                node_name=envelope.node.node_name,
                command="spawn harness worker",
                stderr_tail=str(exc),
            )
            raise
        except BaseException:
            if owners is not None:
                owners.release(invocation)
            raise
        _CP_AFTER_LAUNCH.reached()  # the process exists; nothing about it is durable yet
        try:
            # Phase one: durable BEFORE identity is awaited, so a crash anywhere past
            # this point leaves a real process's ownership recoverable rather than invisible.
            self.ctx.stores.liveness.record_provisional_spawn(
                lease.lease_id,
                pid=pending.pid,
                process_start_time=pending.process_start_time,
                pgid=pending.pgid,
                spawned_at=now,
                harness_id=owner,
                host_settings_revision=self.ctx.config.host_settings_revision,
                runner_settings_revision=self.ctx.config.runner_settings_revision,
                transcripts_root=settings.transcript_root or None,
            )
        except BaseException:
            # Unlike an OS crash, a plain raise here never disarms the trampoline on its
            # own — kill it explicitly instead.
            try:
                self.ctx.process.kill_group(pending.pgid)
            finally:
                if owners is not None:
                    owners.release(invocation)
            raise
        _CP_AFTER_PROVISIONAL.reached()  # ownership durable; identity not yet known
        # Disarmed only now — a crash before this line still kills the worker outright.
        try:
            pending.confirm_durable()
        except BaseException:
            try:
                self.ctx.process.kill_group(pending.pgid)
            finally:
                if owners is not None:
                    owners.release(invocation)
            raise
        # Still blocks the tick pass on one lease — unlike `judge()`'s already-identified,
        # pollable-later wait, there is no durable record shape yet for this one; bound kept short instead.
        try:
            handle = pending.await_identity(self.ctx.config.harness_identity_timeout_seconds)
        except WorkerIdentityError as exc:
            # A real, durably-provisional process — kill it and mark it unidentified;
            # the lease stays OPEN until REAP's sweep closes it via `Attempt.fail` (a retry).
            try:
                self.ctx.process.kill_group(pending.pgid)
            finally:
                if owners is not None:
                    owners.release(invocation)
            failed_at = self.ctx.clock.now()
            self.ctx.stores.liveness.record_identity_failed(lease.lease_id, at=failed_at)
            OutboundFacts(self.ctx).command_failed(
                chunk_id=chunk_id,
                lease_id=lease.lease_id,
                node_name=envelope.node.node_name,
                command="await worker identity",
                stderr_tail=str(exc),
                at=failed_at,
            )
            raise HarnessSpawnError(str(exc)) from exc
        except BaseException:
            try:
                self.ctx.process.kill_group(pending.pgid)
            finally:
                if owners is not None:
                    owners.release(invocation)
            raise
        _CP_AFTER_IDENTITY.reached()  # identity known; not yet the authoritative record
        spawned_session = SessionReference(owner, handle.session_id)
        identified_at = self.ctx.clock.now()
        spawn_cwd = SpawnCwd(
            self.ctx.workspaces.spawn_root(workspace_id), environments[0].workdir if environments else None
        ).path
        # The authoritative session and its generation's transcript segment commit as one.
        with self.ctx.stores.transactions.begin() as unit:
            transaction = unit.lock_set(leases=[lease.lease_id])
            generation = self.ctx.stores.liveness.record_identified_spawn(
                lease.lease_id,
                session=spawned_session,
                identified_at=identified_at,
                harness_version=version,
                transaction=transaction,
            )
            self.ctx.stores.transcript_ledger.open_transcript_segment(
                chunk_id=chunk_id,
                node_id=envelope.node.node_id,
                epoch=lease.epoch,
                generation=generation,
                lease_id=lease.lease_id,
                stamped_at=identified_at,
                session=spawned_session,
                spawn_cwd=spawn_cwd,
                continues_session=True,
                model=lease.model,
                effort=lease.effort,
                transaction=transaction,
            )
        if self.ctx.events is not None:
            # The 'created' mint alone leaves `spawning` -> `running` unannounced.
            self.ctx.events.publish_lease_changed(
                lease.lease_id,
                chunk_id,
                cause="spawned",
            )
        # Keyed on the HANDLE's session id — the authoritative continuation id.
        # Written after the spawn, so a durable fingerprint always implies the prose was sent.
        self.ctx.stores.session.record_session_preamble(spawned_session, fingerprint=rendered.fingerprint, at=now)
        _CP_AFTER_SPAWN.reached()

    def enter_node(
        self, chunk_id: str, envelope: Envelope, environments: list[AcquiredEnvironment], *, via: str
    ) -> None:
        """Spawn into this node, continuing whatever session it resolves to — a
        named pool's head, or a plain resume's own latest session. Either shape's owner failing
        to resolve right now escalates the chunk in place instead of spawning — an operation on
        an existing recorded session no other runner can resume, so nothing here loops a
        blocked mint forever or substitutes a different harness for it."""
        if envelope.node.mode == "shell":
            self.spawn(chunk_id, envelope, environments, via=via)
            return
        spawn_cwd = SpawnCwd(
            self.ctx.workspaces.spawn_root(self.lease_workspace(chunk_id)),
            environments[0].workdir if environments else None,
        ).path
        resume = self.ctx.sessions.resolve_resume(chunk_id, envelope.node, spawn_cwd)
        if resume.owner_unresolvable is not None:
            session, exc = resume.owner_unresolvable
            self._escalate_unresolvable_resume_owner(chunk_id, envelope, session, exc, via=via)
            return
        self.spawn(chunk_id, envelope, environments, via=via, resume_from=resume.session)

    def _escalate_unresolvable_resume_owner(
        self,
        chunk_id: str,
        envelope: Envelope,
        session: SessionReference,
        exc: UnknownHarnessError | UnavailableHarnessError,
        *,
        via: str,
    ) -> None:
        """An existing session's owner — a named pool's head, or a plain resume's own latest
        session — cannot be dispatched to right now. Mints a zero-budget, never-spawned lease
        purely to give ``Attempt.escalate_owner_unresolvable`` an existing lease to close; see
        `blizzard-context:/architecture/crash-correctness/runner.md`."""
        if self.suppressed(start=StartKind.ESCALATION, via=via, chunk_id=chunk_id):
            return
        if not escalation_mint_admitted(self.ctx.stores.escalations.open_escalation_for_chunk(chunk_id)):
            return  # already escalated — nothing here supersedes it
        now = self.ctx.clock.now()
        resumed = self.ctx.sessions.resumption(session)
        minted = self._mint(chunk_id, envelope, resume=resumed, harness_id=session.harness_id, at=now, retries_max=0)
        _CP_AFTER_MINT.reached()
        lease = self.ctx.stores.lease_record.active_lease(minted.lease_id)
        assert lease is not None  # just minted above, and nothing else has touched it yet
        # Deferred: `winter_fleet.runner.lifecycle.attempt` imports `Spawner` at module scope, so
        # importing `Attempt` back at module scope here would cycle.
        from winter_fleet.runner.lifecycle.attempt import Attempt

        Attempt(self.ctx, lease).escalate_owner_unresolvable(session=session, exc=exc, via="resume-owner")

    def _escalate_version_refused(self, lease_id: str, exc: LaunchVersionRefusedError, *, via: str) -> None:
        """Escalate the lease this spawn minted, whose launch a changed harness version refused."""
        lease = self.ctx.stores.lease_record.active_lease(lease_id)
        assert lease is not None  # minted by this same spawn, and nothing else has touched it yet
        # Deferred: `winter_fleet.runner.lifecycle.attempt` imports `Spawner` at module scope, so
        # importing `Attempt` back at module scope here would cycle.
        from winter_fleet.runner.lifecycle.attempt import Attempt

        Attempt(self.ctx, lease).escalate_harness_version_refused(exc, via=via)

    def _escalate_scratch_mismatch(self, lease_id: str, exc: ScratchOwnershipMismatchError, *, via: str) -> None:
        """Escalate the lease this spawn minted, whose scratch path holds a directory it does not own."""
        lease = self.ctx.stores.lease_record.active_lease(lease_id)
        assert lease is not None  # minted by this same spawn, and nothing else has touched it yet
        from winter_fleet.runner.lifecycle.attempt import Attempt  # deferred: attempt imports this module

        Attempt(self.ctx, lease).escalate_scratch_mismatch(exc, via=via)

    def spawn_carrying_owner(
        self,
        chunk_id: str,
        envelope: Envelope,
        environments: list[AcquiredEnvironment],
        *,
        via: str,
        carried_owner: str | None,
    ) -> None:
        """A fresh mint that carries its prior lease's owner: keeps it while ``envelope`` still
        admits it, escalates ``no-acceptable-harness`` without substituting another owner when it
        does not, and selects as an ordinary mint when no owner is carried. Retry and
        interrupted-claim recovery go through here; a continuation or node entry goes through
        ``spawn`` or ``enter_node`` and is never guarded."""
        if envelope.node.mode == "shell":
            self.spawn(chunk_id, envelope, environments, via=via)
            return
        acceptable = envelope.node.session_harnesses
        move = carried_owner_move(carried_owner, acceptable)
        if move is CarriedOwnerMove.REFUSE:
            assert carried_owner is not None  # only a carried owner can be refused
            self.escalate_no_acceptable_harness(
                chunk_id,
                envelope,
                attempted=acceptable,
                skipped=(SkippedHarness(carried_owner, "not-a-member"),),
                via=via,
            )
            return
        self.spawn(chunk_id, envelope, environments, via=via, harness_id=carried_owner)

    def escalate_no_acceptable_harness(
        self,
        chunk_id: str,
        envelope: Envelope,
        *,
        attempted: Sequence[str],
        skipped: Sequence[SkippedHarness],
        via: str,
    ) -> None:
        """No member of the envelope's acceptable harness set could serve this mint: escalate
        the chunk in place rather than mint under the runner default or loop blocked forever.
        Mints an owner-less, never-spawned lease purely to give
        ``Attempt.escalate_no_acceptable_harness`` an existing lease to close — reached alike
        from a fresh mint's exhausted selection and a retry whose recorded owner fell out of the set."""
        lease = self._ownerless_escalation_lease(chunk_id, envelope, via=via)
        if lease is None:
            return
        from winter_fleet.runner.lifecycle.attempt import Attempt

        Attempt(self.ctx, lease).escalate_no_acceptable_harness(attempted=attempted, skipped=skipped, via=via)

    def quarantine_shell_handoff(self, chunk_id: str, envelope: Envelope) -> None:
        """Give an incomplete handoff the same durable hold as a shell lease that lost its binding."""
        lease = self._ownerless_escalation_lease(chunk_id, envelope, via="binding-recovery")
        if lease is None:
            return
        from winter_fleet.runner.lifecycle.attempt import Attempt

        Attempt(self.ctx, lease).quarantine_shell("Incomplete shell route binding")

    def _ownerless_escalation_lease(self, chunk_id: str, envelope: Envelope, *, via: str) -> Lease | None:
        if self.suppressed(start=StartKind.ESCALATION, via=via, chunk_id=chunk_id):
            return None
        if not escalation_mint_admitted(self.ctx.stores.escalations.open_escalation_for_chunk(chunk_id)):
            return None
        minted = self._mint(chunk_id, envelope, resume=None, harness_id=None, at=self.ctx.clock.now(), retries_max=0)
        _CP_AFTER_MINT.reached()
        lease = self.ctx.stores.lease_record.active_lease(minted.lease_id)
        assert lease is not None  # just minted above, and nothing else has touched it yet
        return lease

    def _resolve_harness(self, harness_id: str, *, via: str) -> IHarnessWorkerLifecycle | None:
        """Resolve ``harness_id``, logging and returning ``None`` — never raising — when it
        is unknown or unavailable. Every owner reaching here was already confirmed resolvable
        moments earlier this same call; what still fails here is only a same-tick race or a
        fresh mint's own default."""
        try:
            return self.ctx.harnesses.lifecycle(harness_id)
        except (UnknownHarnessError, UnavailableHarnessError) as exc:
            _log.error(
                "spawn blocked by unavailable harness owner",
                via=via,
                harness_id=harness_id,
                detail=str(exc),
            )
            return None

    def lease_workspace(self, chunk_id: str) -> str | None:
        """The workspace the chunk's newest binding names — every spawn-time read of a workspace goes through it;
        ``None`` when the row names none."""
        binding = self.ctx.stores.environments.newest_binding_for_chunk(chunk_id)
        return binding.workspace_id if binding is not None else None

    def advertised_version(
        self, harness_id: str, observe: Callable[[], str | None], *, selected: IOwnedHarnessSet | None = None
    ) -> str | None:
        """The version this runner advertises for ``harness_id``, which every launch records: the cross-tick cache's
        when the loop wires one, else observed now."""
        versions = selected.versions if selected is not None else self.ctx.harness_versions
        return versions.get(harness_id, observe) if versions is not None else observe()

    def launching[T](
        self,
        harness_id: str,
        observe: Callable[[], str | None],
        launch: Callable[[], T],
        *,
        selected: IOwnedHarnessSet | None = None,
    ) -> tuple[T, str | None]:
        """Launch on ``harness_id``'s advertised version, returning the launch with the version it ran on. A launch
        refused because that version changed has the next snapshot observe it afresh and recalculate its
        availability, then relaunches once on the version just observed — an in-range change clears there. A second
        refusal raises :class:`LaunchVersionRefusedError`. The refusal precedes every durable write and start, so the
        relaunch repeats nothing."""
        version = self.advertised_version(harness_id, observe, selected=selected)
        try:
            return launch(), version
        except HarnessVersionChangedError:
            self._forget_version(harness_id, selected=selected)
        version = self.advertised_version(harness_id, observe, selected=selected)
        try:
            return launch(), version
        except HarnessVersionChangedError as exc:
            self._forget_version(harness_id, selected=selected)
            raise LaunchVersionRefusedError(harness_id, str(exc)) from exc

    def _forget_version(self, harness_id: str, *, selected: IOwnedHarnessSet | None = None) -> None:
        versions = selected.versions if selected is not None else self.ctx.harness_versions
        health = selected.health if selected is not None else self.ctx.harness_health
        if versions is not None:
            versions.forget(harness_id)
        if health is not None:
            health.invalidate(harness_id)

    def generation(self, lease_id: str) -> int:
        """The spawn generation this lease's next start is about to mint — one past the
        durably-recorded count, read *before* that start's own ``record_spawn`` lands."""
        return self.ctx.stores.liveness.lease_generation(lease_id) + 1

    def stdout_path(self, lease_id: str) -> str:
        return self.ctx.worker_files.stdout_path(lease_id, self.generation(lease_id))

    def preamble(self, lease: Lease, bindings: list[EnvBinding]) -> WorkerPreamble:
        """The per-lease identity a resumed worker needs to reach the runner for its lease.

        A resume inherits none of the spawn env, so the identity is re-supplied. Only the
        token's hash is ever persisted, so the token itself is **re-minted** here."""
        lease_token, token_hash = LeaseToken.mint()
        self.ctx.stores.tokens.record_lease_token(lease.lease_id, token_hash, self.ctx.clock.now())
        return WorkerPreamble(
            environments=Environments(bindings).acquired,
            lease_id=lease.lease_id,
            local_api_url=self.ctx.config.local_api_url,
            lease_token=lease_token,
            tmpdir=self.ctx.worker_scratch.ensure(lease.lease_id),
            traceparent=self._traceparent(lease.chunk_id, lease.epoch),
            worker_programs=self.ctx.config.worker_program_tracing,
        )

    def _traceparent(self, chunk_id: str, epoch: int) -> str:
        return step_traceparent(chunk_id, epoch) if self.ctx.config.platform_tracing else ""

    def _mint(
        self,
        chunk_id: str,
        envelope: Envelope,
        *,
        resume: ResumedSession | None,
        harness_id: str | None,
        at: datetime,
        retries_max: int | None = None,
        shell_route_id: str | None = None,
    ) -> MintedLease:
        """Pin the mint's graph artifacts, then — in one unit locking the runner's key, the lock a takeover's fence
        takes — read the chunk's latest epoch, record the lease, stash its capability-token hash, and buffer the
        hub's fact. ``retries_max`` overrides the node's own declared budget when given
        — used only by the two zero-budget, never-spawned escalation mints; every ordinary caller
        leaves it unset. ``harness_id=None`` is the escalation-only mode: no member of the
        acceptable set resolved, so it resolves no stamps and records no mint owner."""
        lease_id = Id.mint(IdPrefix.LEASE, self.ctx.clock).value
        node = envelope.node
        budget = resolved_retries_max(retries_max, node.retries_max, self.ctx.config.node_defaults.retries_max)
        model, effort, compaction_window = (
            self.ctx.sessions.session_stamps(node, resume, harness_id=harness_id)
            if harness_id is not None
            else (None, None, None)
        )
        # Before the mint transaction: a crash here leaves only an orphan row a retry
        # writes again identically — never a lease whose mint's declarations are absent.
        self.ctx.host_stores.graph_artifacts.record_graph_artifacts(
            graph_id=envelope.graph_id,
            artifacts=[
                PinnedGraphArtifact(name=a.name, ordinal=i, kind=a.kind, content=a.content)
                for i, a in enumerate(envelope.graph_artifacts)
            ],
            recorded_at=at,
        )
        # A per-lease capability token: only its hash is stashed durably, the
        # plaintext carried forward to the spawn preamble alone and never persisted.
        token, token_hash = LeaseToken.mint()
        facts = OutboundFacts(self.ctx)
        # One unit: the epoch read, the lease, its mint owner (none for an escalation-only mint), its token hash and
        # its `lease.minted` fact. A crash before the commit leaves no lease; after it, every part of it.
        with self.ctx.stores.transactions.begin() as unit:
            locked = unit.lock_set(keys=[runner_lock(self.ctx.stores.transactions.runner_id)])
            epoch = next_lease_epoch(
                self.ctx.stores.lease_record.latest_epoch(chunk_id, transaction=locked), envelope.epoch
            )
            fact_kind, fact_payload = facts.lease_minted_fact(chunk_id, lease_id, epoch=epoch)
            seq = self.ctx.stores.lease_record.record_mint(
                NewMint(
                    lease=NewLease(
                        lease_id=lease_id,
                        chunk_id=chunk_id,
                        graph_id=envelope.graph_id,
                        node_id=node.node_id,
                        node_name=node.node_name,
                        epoch=epoch,
                        retries_max=budget,
                        checks_timeout_seconds=node.checks_timeout
                        if node.checks_timeout is not None
                        else self.ctx.config.node_defaults.checks_timeout_seconds,
                        time_limit_seconds=node.time_limit_seconds
                        if node.time_limit_seconds is not None
                        else self.ctx.config.node_defaults.time_limit_seconds,
                        nudges=node.nudges if node.nudges is not None else self.ctx.config.node_defaults.nudges,
                        session_name=None if node.mode == "shell" else node.session_name,
                        resolved_model=model,
                        resolved_effort=effort,
                        resolved_compaction_window=compaction_window,
                        graph_name=envelope.graph_name,
                        work_refs=tuple(
                            WorkRefStamp(source=w["source"], ref=w["ref"], label=w.get("label"))
                            for w in envelope.work_refs
                        ),
                        created_at=at,
                        acts_on_hub=node.acts_on_hub,
                    ),
                    harness_id=harness_id,
                    fact_kind=fact_kind,
                    fact_payload=fact_payload,
                    shell=node.mode == "shell",
                    shell_route_id=shell_route_id,
                ),
                transaction=locked,
            )
            self.ctx.stores.tokens.record_lease_token(lease_id, token_hash, at, transaction=locked)
        facts.published(seq, fact_kind, chunk_id, lease_id)
        if self.ctx.events is not None:
            self.ctx.events.publish_lease_changed(lease_id, chunk_id, cause="created")
        return MintedLease(
            lease_id=lease_id, epoch=epoch, token=token, model=model, effort=effort, compaction_window=compaction_window
        )

    def _render(
        self,
        chunk_id: str,
        lease_id: str,
        environments: list[AcquiredEnvironment],
        workspace_id: str | None,
        *,
        node_name: str,
        resume: ResumedSession | None,
    ) -> Preamble:
        # The lease's workspace's standing prompt; a binding naming no workspace has none.
        workspace_prompt = self.ctx.workspaces.prompt(workspace_id)
        # `prior` is read ONLY when this spawn resumes a session, so a fresh one can
        # never elide prose it has never seen; nothing recorded reads `None` and renders in full.
        return Preamble.of(
            runner_prompt=self.ctx.config.runner_prompt,
            workspace_prompt=workspace_prompt,
            environments=environments,
            lease_id=lease_id,
            runner_id=registered_runner_id(self.ctx.identity),
            chunk_id=chunk_id,
            prior=self.ctx.stores.session.session_preamble_fingerprint(resume.session) if resume else None,
            node=node_name,
            prior_node=resume.lease.node_name if resume and resume.lease else None,
            repository_bases=self._repository_bases(chunk_id, environments, workspace_id),
        )

    def _repository_bases(
        self, chunk_id: str, environments: list[AcquiredEnvironment], workspace_id: str | None
    ) -> list[tuple[str, str, str]]:
        """Each targeted repository with a worktree in ``environments``, as ``owner/repo`` and the branch it was
        prepared at — read from the chunk's binding, so a resume names what the fresh spawn did."""
        targets = self.ctx.stores.environments.held_targets(chunk_id)
        provider = self.ctx.workspaces.provider(workspace_id)
        if not targets or provider is None:
            return []
        bases: dict[str, tuple[str, str]] = {}
        for env in environments:
            for repo in provider.repos(env.environment_id):
                target = target_naming(targets, repo.origin_url, repo.name)
                if target is not None:
                    bases.setdefault(target.qualified, (target.base_branch, target.history))
        return [(name, base, history) for name, (base, history) in sorted(bases.items())]

    def _worker_preamble(
        self,
        chunk_id: str,
        lease: MintedLease,
        environments: list[AcquiredEnvironment],
        rendered: Preamble,
        workspace_id: str | None,
    ) -> WorkerPreamble:
        generation = self.generation(lease.lease_id)
        return WorkerPreamble(
            environments=environments,
            lease_id=lease.lease_id,
            local_api_url=self.ctx.config.local_api_url,
            workspace_root=self.ctx.workspaces.spawn_root(workspace_id),
            prompt_prefix=rendered.text,
            stdout_path=self.ctx.worker_files.stdout_path(lease.lease_id, generation),
            stderr_path=self.ctx.worker_files.stderr_path(lease.lease_id, generation),
            lease_token=lease.token,
            tmpdir=self.ctx.worker_scratch.ensure(lease.lease_id),
            traceparent=self._traceparent(chunk_id, lease.epoch),
            worker_programs=self.ctx.config.worker_program_tracing,
        )
