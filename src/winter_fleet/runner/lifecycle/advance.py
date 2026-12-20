"""The ADVANCE sweep: judge each exited worker and drive every held chunk through its graph."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from winter_fleet.foundation.leases import LeaseClosureReason
from winter_fleet.runner.environments.recovery import IWriteBindingRecoveryRepository, pending_recovery_chunks
from winter_fleet.runner.environments.repository import EnvBinding, IWriteEnvironmentRepository, group_bindings_by_chunk
from winter_fleet.runner.hub.chunk_status_cache import MissingChunkCursor
from winter_fleet.runner.hub.outbound_buffer import IWriteOutboundRepository
from winter_fleet.runner.leases.asks import IWriteAskRepository
from winter_fleet.runner.leases.elicitation import IWriteElicitationRepository, PendingElicitation
from winter_fleet.runner.leases.liveness import IWriteLeaseLivenessRepository
from winter_fleet.runner.leases.model import Lease
from winter_fleet.runner.leases.overload import IWriteOverloadRepository, backing_off_facts
from winter_fleet.runner.leases.record import IWriteLeaseRecordRepository
from winter_fleet.runner.leases.resume_intent import IWriteLeaseResumeIntentRepository
from winter_fleet.runner.lifecycle.attempt import Attempt
from winter_fleet.runner.lifecycle.binding_recovery import RecoveryStores, mismatched_active_chunks
from winter_fleet.runner.lifecycle.dormant import DormantSession, DormantStores
from winter_fleet.runner.lifecycle.held_chunk import HeldChunk, HeldChunkContext
from winter_fleet.runner.lifecycle.judgement.judgement import (
    Judgement,
    JudgementContext,
    KnownElicitation,
    elicitation_still_pending,
)
from winter_fleet.runner.lifecycle.model import (
    AdvanceMove,
    AwaitElicitation,
    BackOff,
    Classify,
    CloseOverloadStreak,
    CollectElicitation,
    Judge,
    ParkOnAsk,
    ParkOnUsageLimit,
    RecordOverload,
    TakeoverHolds,
    advance_move,
    exited_worker_classified_move,
    exited_worker_elicitation_move,
    exited_worker_settled_move,
)
from winter_fleet.runner.lifecycle.orphan import orphan_resultless_exit
from winter_fleet.runner.lifecycle.shell_recovery import recovery_owns
from winter_fleet.runner.lifecycle.shell_run import ShellContext, ShellStores, advance_shell
from winter_fleet.runner.lifecycle.shell_runs import cancel_shell
from winter_fleet.runner.lifecycle.spawn import Spawner
from winter_fleet.runner.lifecycle.takeover import IWriteTakeoverRepository
from winter_fleet.runner.lifecycle.usage_limit import classify_worker_usage_limit, mark_and_park_worker
from winter_fleet.runner.throttle.overload import classify_worker_overload, record_worker_overload, reset_if_streak_open
from winter_fleet.runner.throttle.pause import IWritePauseRepository, PausePark, RunnerBrakes


class AdvanceStores(DormantStores, RecoveryStores, ShellStores, Protocol):
    """The repositories the sweep's own body reads, each at the type its base already declares."""

    @property
    def binding_recovery(self) -> IWriteBindingRecoveryRepository: ...
    @property
    def outbound(self) -> IWriteOutboundRepository: ...
    @property
    def asks(self) -> IWriteAskRepository: ...
    @property
    def pause(self) -> IWritePauseRepository: ...
    @property
    def elicitations(self) -> IWriteElicitationRepository: ...
    @property
    def environments(self) -> IWriteEnvironmentRepository: ...
    @property
    def overload(self) -> IWriteOverloadRepository: ...
    @property
    def liveness(self) -> IWriteLeaseLivenessRepository: ...
    @property
    def resume_intent(self) -> IWriteLeaseResumeIntentRepository: ...
    @property
    def takeover(self) -> IWriteTakeoverRepository: ...
    @property
    def lease_record(self) -> IWriteLeaseRecordRepository: ...


class AdvanceContext(JudgementContext, HeldChunkContext, ShellContext, Protocol):
    """What the ADVANCE sweep reads: every collaborator's context, and the stores it reads itself."""

    @property
    def missing_chunk_cursor(self) -> MissingChunkCursor: ...
    @property
    def stores(self) -> AdvanceStores: ...


@dataclass(frozen=True)
class AdvanceSweep:
    ctx: AdvanceContext

    def run(self) -> None:
        """Judge finished workers and move chunks through the graph.

        Two responsibilities: an exited session-bearing worker is a done declaration to judge and
        buffer, and a held chunk with no active lease is driven separately.
        """
        ctx = self.ctx
        recovering = pending_recovery_chunks(ctx.stores.binding_recovery)
        mismatched = mismatched_active_chunks(ctx)
        pending = ctx.stores.outbound.pending_submission_lease_ids()
        ask_parks = ctx.stores.asks.open_parks()  # hoisted: each ask-parked lease's open park, one read per tick
        open_parks = ctx.stores.pause.open_pause_parks()  # hoisted: the parks' teardown facts, one read per tick
        in_flight_elicitations = ctx.stores.elicitations.in_flight_elicitations_by_lease()  # hoisted: same, by lease id
        bindings_by_chunk = group_bindings_by_chunk(
            ctx.stores.environments.held_bindings()
        )  # hoisted: one read, a pass
        # Read when a pause-parked lease first needs it, and dropped after each exited-worker handler: that
        # path alone engages brakes, and a later lease must not wake under a value read before one engaged.
        brakes: RunnerBrakes | None = None
        backing_off = backing_off_facts(ctx.stores.overload, ctx.stores.liveness, ctx.stores.elicitations)
        resume_intents = ctx.stores.resume_intent.resume_intent_lease_ids()
        takeovers = TakeoverHolds.of(ctx.stores.takeover.open_takeovers())
        active = ctx.stores.lease_record.list_active_leases()
        shells = ctx.stores.lease_record.shell_attempts([lease.lease_id for lease in active])
        for lease in active:
            if lease.chunk_id in recovering:
                continue
            journal = shells.get(lease.lease_id)
            if journal is not None:
                phase = journal.phase
                if lease.lease_id in pending or phase == "submitted":
                    continue
                if phase == "route_ended":
                    attempt = Attempt(ctx, lease, journal=journal)
                    if attempt.detached():
                        attempt.abandon(via="shell route ended")
                    else:
                        attempt.close(LeaseClosureReason.PREEMPTED, ctx.clock.now())
                elif lease.chunk_id in mismatched or takeovers.holds_lease(lease):
                    cancel_shell(ctx, lease)
                elif phase == "denied":
                    Attempt(ctx, lease, journal=journal).reject_shell(via="shell mint denied")
                elif phase in ("admitted", "running"):
                    if phase == "running" and recovery_owns(ctx, lease, journal, retry=True):
                        continue
                    if lease.lease_id in ctx.shell_runs.active or Spawner(ctx).brakes().starts_processes:
                        advance_shell(ctx, lease, journal)
                        worker = ctx.shell_runs.active.get(lease.lease_id)
                        if worker is not None and not worker.cancel.is_set() and not worker.done.is_set():
                            ctx.stores.liveness.record_heartbeat(lease_id=lease.lease_id, beat_at=ctx.clock.now())
                continue
            if lease.chunk_id in mismatched:
                ask = ctx.stores.asks.unforwarded_ask(lease.lease_id)
                complete = lease.pid is not None and lease.process_start_time is not None and lease.pgid is not None
                dormant = (
                    ask is not None
                    and complete
                    and lease.pid is not None
                    and lease.process_start_time is not None
                    and lease.pgid is not None
                    and not ctx.process.is_alive(lease.pid, lease.process_start_time)
                    and not ctx.process.group_alive(lease.pgid)
                )
                move = advance_move(
                    lease,
                    taken_over=False,
                    resume_marked=False,
                    pending_submission=False,
                    pause_parked=False,
                    ask_parked=False,
                    backing_off=False,
                    alive=False,
                    recovering=False,
                    mismatched=True,
                    dormant=dormant,
                    unforwarded_ask=ask is not None,
                )
                if move is AdvanceMove.PARK_MISMATCHED_ASK and ask is not None:
                    DormantSession(ctx, lease).park_on_ask(ask)
                continue
            park = open_parks.get(lease.lease_id)
            move = advance_move(
                lease,
                taken_over=takeovers.holds_lease(lease),
                resume_marked=lease.lease_id in resume_intents,
                pending_submission=lease.lease_id in pending,
                pause_parked=park is not None,
                ask_parked=lease.lease_id in ask_parks,
                backing_off=lease.lease_id in backing_off,
                alive=lease.pid is not None and ctx.process.is_alive(lease.pid, lease.process_start_time or ""),
            )

            def drive(lease: Lease = lease, move: AdvanceMove = move, park: PausePark | None = park) -> None:
                nonlocal brakes
                if move is AdvanceMove.ON_UNPAUSE and park is not None:
                    if brakes is None:
                        brakes = Spawner(ctx).brakes()
                    DormantSession(ctx, lease).on_unpause(
                        park,
                        in_flight_elicitations.get(lease.lease_id),
                        bindings=bindings_by_chunk.get(lease.chunk_id, []),
                        ask_parked=lease.lease_id in ask_parks,
                        brakes=brakes,
                    )
                elif move is AdvanceMove.ON_ANSWER and lease.lease_id in ask_parks:
                    if brakes is None:
                        brakes = Spawner(ctx).brakes()
                    DormantSession(ctx, lease).on_answer(ask_parks[lease.lease_id], brakes=brakes)
                elif move is AdvanceMove.ON_OVERLOAD_BACKOFF:
                    fact = backing_off[lease.lease_id]
                    if fact.due(ctx.clock.now()):  # a not-due lease reads no brakes
                        if brakes is None:
                            brakes = Spawner(ctx).brakes()
                        DormantSession(ctx, lease).on_overload_backoff(fact, brakes=brakes)
                elif move is AdvanceMove.EXITED:
                    self._advance_exited_worker(
                        lease, bindings_by_chunk.get(lease.chunk_id, []), in_flight_elicitations.get(lease.lease_id)
                    )
                    brakes = None

            # One lease's refused launch escalates that lease alone; the pass goes on to the rest.
            if Attempt(ctx, lease, journal=journal).escalating_refused_launch(drive, via=f"advance-{move.value}"):
                brakes = None  # the handler it cut short may have engaged a brake, as the exited path does

        # Read AFTER the loop above, not the same set it started with (`bzh:bulk-reconstitution`):
        # that loop can close a lease whose chunk this one must now drive in the same pass.
        active_chunk_ids = ctx.stores.lease_record.active_lease_chunk_ids()
        held = [
            chunk_id
            for chunk_id in ctx.stores.environments.live_tenure_chunk_ids()
            if chunk_id not in active_chunk_ids and chunk_id not in recovering and chunk_id not in mismatched
        ]
        # Only re-drive failures that predate this sweep. A just-failed attempt already tried its envelope once.
        retries = ctx.stores.lease_record.interrupted_shell_retries(set(held) - {lease.chunk_id for lease in active})
        for chunk_id in held:
            if chunk_id in retries:
                failed, route_id = retries[chunk_id]
                if failed.lease_id in pending or takeovers.covers(chunk_id):
                    continue
                if Attempt(ctx, failed).recover_shell_retry(route_id):
                    continue
            HeldChunk(ctx, chunk_id).drive(takeovers)

    def _advance_exited_worker(
        self, lease: Lease, bindings: list[EnvBinding], hoisted_elicitation: PendingElicitation | None
    ) -> None:
        """Collect an in-flight elicitation, else park on an open ask, else launch the verdict
        elicitation.

        The in-flight check runs BEFORE the ask pre-check: once a launch is durable, this
        lease's every later pass is a collect, not a fresh judge — and collecting must not be
        pre-empted by an ask the worker raised *during its live turns, before it exited* (the
        ordinary ask-and-exit shape below). An ask raised *during the elicitation itself* is a
        different case, handled inside `Judgement._judged` after the verdict parse returns
        ``None`` — this pre-check cannot see that one; it is recorded mid-elicitation."""
        if lease.session_id is None:
            return  # not spawned — REAP's residue (guarded by the caller too)
        ctx = self.ctx
        # The tick's map is keyed by lease alone; the singular read it replaces also matched the epoch.
        elicitation = (
            hoisted_elicitation
            if hoisted_elicitation is not None and hoisted_elicitation.epoch == lease.epoch
            else None
        )
        match exited_worker_elicitation_move(
            elicitation=elicitation,
            still_pending=elicitation is not None and elicitation_still_pending(ctx, elicitation),
        ):
            case AwaitElicitation():
                return
            case CollectElicitation(elicitation=launched):
                judgement = Judgement.of(ctx, lease, bindings=bindings)
                if judgement is not None:
                    judgement.collect(launched)
                return
            case Classify():
                pass
        # A usage limit and a provider overload are classified ahead of the ask pre-check and
        # judging alike: the exit is neither an ask nor a verdict to judge, it is the harness
        # itself reporting it could not run at all. Both read the one `output`/`lines` pair.
        generation = ctx.stores.liveness.lease_generation(lease.lease_id)
        output = ctx.worker_files.read_stdout(lease.lease_id, generation)
        # Ahead of every move below: a worker gone without its result may have left its turn running past it.
        orphan_resultless_exit(ctx, lease, output, via="exit")
        lines = ctx.usage.worker_transcript_lines(lease, bindings, generation=generation)
        limit = classify_worker_usage_limit(ctx, lease, output, lines)
        overload = None if limit is not None else classify_worker_overload(ctx, lease, output, lines)
        backing_off = False
        match exited_worker_classified_move(limit=limit, overload=overload):
            case ParkOnUsageLimit(limit=parked):
                mark_and_park_worker(ctx, lease, parked, generation=generation)
                return
            case RecordOverload(overload=recorded):
                # False at the streak limit: fall through to today's ordinary path below.
                backing_off = record_worker_overload(ctx, lease, recorded, generation=generation)
            case CloseOverloadStreak():
                reset_if_streak_open(ctx, lease)
        # Ask-and-exit: an exit holding an unforwarded ask is a park, an exit with neither is a
        # failure. Not a spawn, so it proceeds regardless of the local brake.
        match exited_worker_settled_move(backing_off=backing_off, ask=ctx.stores.asks.unforwarded_ask(lease.lease_id)):
            case BackOff():
                return  # backing off in place — the next tick's `backing_off_facts` picks it up
            case ParkOnAsk(ask=ask):
                DormantSession(ctx, lease).park_on_ask(ask)
                return
            case Judge():
                pass
        judgement = Judgement.of(
            ctx, lease, bindings=bindings, generation=generation, known_elicitation=KnownElicitation(elicitation)
        )
        if judgement is not None:
            judgement.run()

        # Every other shape keeps its binding and is polled again next tick.
