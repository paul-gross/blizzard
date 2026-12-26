"""A lease whose worker is gone but whose session survives — parking into it, and waking it."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Protocol

from winter_fleet.foundation.crash import CrashPoint, crashpoint
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.foundation.logging import get_logger
from winter_fleet.runner.environments.provider import AcquiredEnvironment
from winter_fleet.runner.environments.repository import EnvBinding
from winter_fleet.runner.environments.workspaces import IWorkspaceAcquisition
from winter_fleet.runner.harness.adapter import IHarnessWorkerLifecycle
from winter_fleet.runner.harness.harness_set import WorkerInvocation
from winter_fleet.runner.harness.registry import (
    IHarnessProviderOverloadRegistry,
    UnavailableHarnessError,
    UnknownHarnessError,
)
from winter_fleet.runner.harness.spawn_cwd import SpawnCwd
from winter_fleet.runner.hub.client import ChunkNotFoundError, HubClientError
from winter_fleet.runner.hub.outbound import OutboundFacts
from winter_fleet.runner.leases.asks import OpenAsk, QuestionPark
from winter_fleet.runner.leases.elicitation import PendingElicitation
from winter_fleet.runner.leases.model import Lease, ParkResume
from winter_fleet.runner.leases.operator_requests import IReadAttachmentRepository
from winter_fleet.runner.leases.overload import OverloadExit
from winter_fleet.runner.lifecycle.attempt import Attempt
from winter_fleet.runner.lifecycle.judgement.check_runner import ICheckRunner
from winter_fleet.runner.lifecycle.judgement.checks import IWriteCheckRepository
from winter_fleet.runner.lifecycle.judgement.git_commits import GitCommitsContext, GitCommitsStores
from winter_fleet.runner.lifecycle.model import (
    Fenced,
    RestartDisposition,
    UnpauseMove,
    answer_ready,
    park_names_elicitation,
    pause_park_drain_expired,
    restart_disposition,
    routed_away,
    unpause_move,
)
from winter_fleet.runner.lifecycle.orphan import orphan_session
from winter_fleet.runner.lifecycle.registration import registered_runner_id
from winter_fleet.runner.lifecycle.spawn import SpawnConfig, Spawner, SuppressionCause
from winter_fleet.runner.lifecycle.usage_limit import UsageLimitContext, UsageLimitHarnesses, UsageLimitStores
from winter_fleet.runner.process.owned_process import kill_owned_process, owned_process_alive
from winter_fleet.runner.throttle.gate import StartKind
from winter_fleet.runner.throttle.overload import OverloadConfig, OverloadContext, OverloadStores
from winter_fleet.runner.throttle.pause import PausePark, RunnerBrakes
from winter_fleet.runner.throttle.release import Release, ReleaseContext, ReleaseReason, releases_usage_limited
from winter_fleet.runner.transactions import IRunnerUnits
from winter_fleet.runner.transcripts.invocation_boundaries import worker_boundary_open
from winter_fleet.runner.transcripts.transcript_pump import PUMP_LEASE_MAX_SECONDS, TranscriptPump
from winter_fleet.runner.usage.recorder import UsageRecorder

_log = get_logger("winter_fleet.runner.loop")

#: The message RESUME delivers into a marked session on a restart — ``#``-prefixed so it is
#: inert in prose and in a behavior script alike. The exact prose is unpinned.
_RESTART_MESSAGE = "# The supervisor restarted; continue your task where you left off."

#: The message ADVANCE delivers into a session the operator paused and resumed.
#: Same inert ``#``-prefixed framing; the exact prose is unpinned.
UNPAUSE_MESSAGE = "# The operator resumed this chunk; continue your task where you left off."

#: The message a worker generation's own overload backoff delivers on wake.
#: Same inert ``#``-prefixed framing; the exact prose is unpinned.
_OVERLOAD_BACKOFF_MESSAGE = "# The provider was overloaded; retrying automatically."


@dataclass(frozen=True)
class WakePoints:
    """The three crash points one :meth:`DormantSession._wake` reaches, chosen by its caller
    so each point is named for the scenario family that reaches it."""

    after_boundary: CrashPoint
    after_launch: CrashPoint
    after_record: CrashPoint

    def boundary_recorded(self) -> None:
        """The resume invocation boundary is durable; the session is not yet resumed."""
        self.after_boundary.reached()

    def launched(self) -> None:
        """The resumed process exists; nothing about it is durable yet."""
        self.after_launch.reached()

    def recorded(self) -> None:
        """The resumed pid is durably recorded; the launch is not yet disarmed."""
        self.after_record.reached()


# The restart re-attach. `_wake`'s own middle (a resumed process launched but not yet
# durably recorded) is armed exactly like SPAWN's two-phase mint, below; recovery
# re-runs RESUME idempotently regardless of which of these four windows a crash lands in.
# The restart, unpause, overload and nudge wakes all reach `_wake` under these names.
_CP_RESUME_AFTER_KILL = crashpoint("resume.after-kill.before-reattach", "survivor killed; session not yet re-attached")
_CP_RESUME_AFTER = crashpoint("resume.after-reattach", "session re-attached under the same lease; intent cleared")
_RESUME_WAKE_POINTS = WakePoints(
    # The transcript invocation boundary: a plain resume's own new pre-launch write.
    after_boundary=crashpoint(
        "resume.wake.after-boundary-record.before-launch",
        "resume invocation boundary durable; session not yet resumed",
    ),
    after_launch=crashpoint("resume.wake.after-launch.before-record", "resumed process exists; pid not yet durable"),
    after_record=crashpoint("resume.wake.after-record", "resumed pid durably recorded; launch not yet disarmed"),
)

# The answer wake. The park resume rides the pid record's own transaction, so a crash before
# it leaves the park open (the trampoline kills the launch; ON_ANSWER re-wakes once) and a
# crash after it leaves the park resumed with the pid owned — an ordinary recorded generation.
_ANSWER_WAKE_POINTS = WakePoints(
    after_boundary=crashpoint(
        "answer.wake.after-boundary-record.before-launch",
        "answer-wake invocation boundary durable; session not yet resumed with the answer",
    ),
    after_launch=crashpoint(
        "answer.wake.after-launch.before-record", "answer-resumed process exists; pid and park resume not yet durable"
    ),
    after_record=crashpoint(
        "answer.wake.after-record",
        "answer-resumed pid, park resume and answer receipt durable; launch not yet disarmed",
    ),
)


class DormantStores(UsageLimitStores, GitCommitsStores, OverloadStores, Protocol):
    @property
    def transactions(self) -> IRunnerUnits: ...
    @property
    def attachments(self) -> IReadAttachmentRepository: ...
    @property
    def checks(self) -> IWriteCheckRepository: ...


class DormantConfig(SpawnConfig, OverloadConfig, Protocol):
    @property
    def gates(self) -> tuple[str, ...]: ...
    @property
    def shutdown_drain_seconds(self) -> float: ...
    @property
    def judgement_verdict_stale_after_seconds(self) -> int: ...


class DormantHarnesses(UsageLimitHarnesses, IHarnessProviderOverloadRegistry, Protocol):
    """What dormant handling reads of the registry: usage-limit's slices plus provider overload."""


class DormantContext(UsageLimitContext, GitCommitsContext, OverloadContext, ReleaseContext, Protocol):
    @property
    def harnesses(self) -> DormantHarnesses: ...
    def harnesses_for_lease(self, lease_id: str) -> DormantHarnesses: ...
    def harnesses_for_judge(self, lease_id: str) -> DormantHarnesses: ...
    @property
    def stores(self) -> DormantStores: ...
    @property
    def config(self) -> DormantConfig: ...
    @property
    def workspaces(self) -> IWorkspaceAcquisition: ...
    @property
    def usage(self) -> UsageRecorder: ...
    @property
    def check_runner(self) -> ICheckRunner | None: ...


class PauseParkSettle(StrEnum):
    """How a pause park's teardown stood: still draining, settled with any in-flight elicitation
    record left standing, or settled and the named elicitation's record cleared."""

    UNSETTLED = "unsettled"
    SETTLED = "settled"
    CLEARED = "cleared"


@dataclass(frozen=True)
class DormantSession:
    """A lease with no live worker but a session still resumable under it — parked on a
    question, parked on an operator pause, or marked for restart-resume.

    Every wake here rewrites only ``pid``/``process_start_time``: same lease, same epoch, same
    session, so **no retry is consumed** by going dormant and coming back."""

    ctx: DormantContext
    lease: Lease

    def resume_on_unmet_produces(
        self, message: str, bindings: list[EnvBinding], *, transcript_drained: bool = False
    ) -> None:
        """Resume a session that exited with required ``produces:`` unattached, instead of
        judging it — no retry consumed, no epoch bumped. Owner resolution is
        checked **before** the generation's spend is recorded (the same "resolve before any
        mutation" shape :meth:`_restart` uses), so an unresolvable owner defers or escalates
        rather than recording a spend for a wake that never happens."""
        lease = self.lease
        harness = self._resolve_harness(via="unmet-produces-resume")
        if harness is None:
            return
        self.ctx.usage.record_worker(lease, bindings)
        # The nudge already opened its own boundary at the call site — `_wake` self-
        # determines this and skips opening a second one, even for a LATER, unrelated wake.
        woke = self._wake(message, bindings, harness=harness, transcript_drained=transcript_drained)
        if woke is None:
            return
        pid, _, _ = woke
        _log.info(
            "resumed premature exit for unmet produces",
            chunk_id=lease.chunk_id,
            lease_id=lease.lease_id,
            epoch=lease.epoch,
            pid=pid,
        )

    def park_on_ask(self, ask: OpenAsk) -> None:
        """Park the chunk on a question: forward it to the hub and stop the stall clock; env
        bindings stay held so the session is warm for the resume. Only the usage record needs
        a harness, so an unresolvable one skips that record and nothing else."""
        lease = self.lease
        now = self.ctx.clock.now()
        bindings = self.ctx.stores.environments.bindings_for_chunk(lease.chunk_id)
        if self._resolve_harness_for_usage_only(via="park-on-ask-usage") is not None:
            self.ctx.usage.record_worker(lease, bindings)
        OutboundFacts(self.ctx).question_asked(lease, ask, at=now)
        self.ctx.stores.asks.record_park(
            lease_id=lease.lease_id, chunk_id=lease.chunk_id, question_id=ask.question_id, parked_at=now
        )
        if self.ctx.events is not None:
            # LeaseActivity.state flips to "parked" — see LeaseChangeCause's own doc
            # (src/winter_fleet/wire/sse_runner.py) for why this cause isn't record_closure's "parked".
            self.ctx.events.publish_lease_changed(
                lease.lease_id,
                lease.chunk_id,
                cause="dormant",
            )
        _log.info("chunk parked on question", chunk_id=lease.chunk_id, question_id=ask.question_id)

    def restart_or_release(self, fenced: Fenced) -> None:
        """Apply this restart-marked lease's disposition: ``src/winter_fleet/runner/lifecycle/model.py``'s
        ``restart_disposition``."""
        lease = self.lease
        try:
            view = self.ctx.chunk_views.get(lease.chunk_id)
        except ChunkNotFoundError:
            # The chunk is gone outright (e.g. a store reset) — terminal, not retryable; abandon
            # now rather than leave the intent open for PULL's lease reconcile to find later.
            Attempt(self.ctx, lease).abandon(via="resume")
            return
        except HubClientError:
            # Hub unreachable — the intent is durable and the envs stay held. Resuming blind
            # would risk re-asserting authority over a chunk that may have been reassigned.
            return
        runner_id = registered_runner_id(self.ctx.identity)
        if runner_id is None:
            return  # whether the route is still ours waits for the first registration; the intent is durable
        disposition = restart_disposition(view, runner_id, fenced=fenced.out(view, lease))
        if disposition is RestartDisposition.PARK:
            Attempt(self.ctx, lease).park_paused(via="resume")
        elif disposition is RestartDisposition.PREEMPT:
            Attempt(self.ctx, lease).preempt(via="resume")
        elif disposition is RestartDisposition.RESTART:
            self._restart()
        elif disposition is RestartDisposition.HOLD:
            _log.warning("restart held — chunk status not recognized", chunk_id=lease.chunk_id, status=str(view.status))
        else:
            Attempt(self.ctx, lease).abandon(via="resume")

    def on_answer(self, park: QuestionPark, *, brakes: RunnerBrakes) -> None:
        """Poll a parked lease's question — ``park`` is the sweep's read of its open park — and on an
        answer, resume the dormant session.

        Crash-safe and re-runnable: an unanswered question polls as a no-op and the stall clock
        stays stopped. Once answered the agent is reconstituted under the same session and step."""
        lease = self.lease
        if Spawner(self.ctx).suppressed(
            start=StartKind.CONTINUATION,
            via="answer-resume",
            chunk_id=lease.chunk_id,
            lease_id=lease.lease_id,
            brakes=brakes,
        ):
            return
        try:
            question = self.ctx.hub.get_question(park.question_id)
        except HubClientError:
            return  # hub unreachable — the park is durable; retry next tick
        if not answer_ready(question):
            return  # still waiting — stall clock stays stopped
        bindings = self.ctx.stores.environments.bindings_for_chunk(lease.chunk_id)
        if not bindings:
            _log.warning("answered park with no bound env — cannot resume", chunk_id=lease.chunk_id)
            return
        harness = self._resolve_harness(via="answer-resume")
        if harness is None:
            return
        # The human framing rides a leading `#` comment line and the answer itself is the
        # payload; the exact prose is unpinned.
        who = question.answered_by or "operator"
        facts = OutboundFacts(self.ctx)
        receipt_kind, receipt_payload = facts.answer_delivered_fact(lease, park.question_id)
        woke = self._wake(
            f"# Answer from {who}. Continue.\n{question.answer}",
            bindings,
            harness=harness,
            points=_ANSWER_WAKE_POINTS,
            park_resume=ParkResume(park.question_id, receipt_kind, receipt_payload),
        )
        if woke is None:
            return
        pid, _, receipt_seq = woke
        assert receipt_seq is not None
        if self.ctx.events is not None:
            self.ctx.events.publish_ask_changed(
                lease.lease_id,
                lease.chunk_id,
                park.question_id,
                cause="answered",
            )
        facts.published(receipt_seq, receipt_kind, lease.chunk_id, lease.lease_id)
        _log.info("resumed dormant session with answer", chunk_id=lease.chunk_id, question_id=park.question_id, pid=pid)

    def _offer_usage_limited(self, bindings: list[EnvBinding]) -> None:
        """Give a usage-limited lease's chunk back to the queue while its floor still declines. The parked
        generation's usage is booked first — a replay under its invocation's key on a refused offer or a later wake
        books nothing twice — so letting go loses none of it. Only the hub's acceptance abandons the lease: closed
        ``released``, its park with it, no epoch bumped and no retry spent."""
        lease = self.lease
        self.ctx.usage.record_worker(lease, bindings)
        Release(self.ctx).offer(
            lease.chunk_id,
            epoch=lease.epoch,
            route_token=self.ctx.stores.tokens.route_token(lease.chunk_id),
            reason=ReleaseReason.USAGE_LIMITED,
            then=lambda: Attempt(self.ctx, lease).abandon(killed=True, via="release"),
        )

    def on_unpause(
        self,
        park: PausePark,
        elicitation: PendingElicitation | None,
        *,
        bindings: list[EnvBinding],
        ask_parked: bool,
        brakes: RunnerBrakes,
    ) -> None:
        """Finish a pause park's teardown, then poll its chunk; once the operator resumes it, restart
        its session. The teardown runs ahead of every read and move below,
        since a kill is not a spawn and the interrupted envelope is owed its recording regardless.
        The pause itself spends no retry, though a time limit runs on through it; an **ask-parked** lease
        returns early even once unpaused, so a lift never conjures an absent answer.
        ``elicitation``, ``bindings``, ``ask_parked`` and ``brakes`` are the tick's hoisted reads
        (``bzh:bulk-reconstitution``) of this lease's in-flight elicitation, if any, its chunk's
        bindings, whether it is also ask-parked, and the runner's brakes. The elicitation still
        standing at resume time follows from the settle outcome, since settling is the only
        thing that clears it."""
        lease = self.lease
        settle = self.pause_park_settled(park, elicitation, bindings)
        if settle is PauseParkSettle.UNSETTLED:
            return
        try:
            view = self.ctx.chunk_views.get(lease.chunk_id)
        except ChunkNotFoundError:
            # The chunk is gone outright — not this step's abandon to make; the reconcile sweep
            # owns it and runs ahead of this step in the same tick.
            return
        except HubClientError:
            return  # hub unreachable — the park is durable; retry next tick
        now = self.ctx.clock.now()
        # The hoisted record stands unless settling just cleared it; its epoch is the lease's own to match.
        standing = (
            elicitation
            if settle is PauseParkSettle.SETTLED and elicitation is not None and elicitation.epoch == lease.epoch
            else None
        )
        runner_id = registered_runner_id(self.ctx.identity)
        if runner_id is None:
            return  # stays parked: whether the route is still ours waits for the first registration
        suppression = Spawner(self.ctx).suppression(
            start=StartKind.CONTINUATION,
            via="pause-resume",
            chunk_id=lease.chunk_id,
            lease_id=lease.lease_id,
            brakes=brakes,
        )
        if not routed_away(view, runner_id) and releases_usage_limited(
            self.ctx.config.throttle,
            park,
            operator_holds=view.pause is not None or ask_parked,
            declined=suppression is not None and suppression.cause is SuppressionCause.DECLINED,
        ):
            self._offer_usage_limited(bindings)
            return
        move = unpause_move(
            view,
            runner_id,
            braked=suppression is not None,
            ask_parked=ask_parked,
            judge_parked=standing is not None,
            has_env_and_session=bool(bindings) and lease.session is not None,
        )
        if move is UnpauseMove.WAIT:
            return  # still paused, braked, or detached while parked — PULL's sweep abandons it, not this step
        if move is UnpauseMove.CLEAR_AWAIT_ANSWER:
            # Dormant on a question underneath the pause: clearing the pause-park is the whole
            # action, and an answer — not this resume — restarts it.
            self.ctx.stores.pause.record_pause_park_resume(lease_id=lease.lease_id, resumed_at=now)
            _log.info("pause lifted on an ask-parked chunk — awaiting its answer", chunk_id=lease.chunk_id)
            return
        if move is UnpauseMove.RELAUNCH_JUDGE and standing is not None:
            self.resume_judge_usage_limit_park(now, superseded_invocation=iso_utc(standing.first_launched_at))
            return
        if move is UnpauseMove.CANNOT_RESUME:
            _log.warning("unpaused chunk has no warm env/session — cannot resume", chunk_id=lease.chunk_id)
            return
        harness = self._resolve_harness(via="unpause-resume")
        if harness is None:
            return
        # The paused generation's own usage — recorded before `_wake` mints the new one.
        self.ctx.usage.record_worker(lease, bindings)
        woke = self._wake(UNPAUSE_MESSAGE, bindings, harness=harness, at=now)
        if woke is None:
            return
        pid, _, _ = woke
        self.ctx.stores.pause.record_pause_park_resume(lease_id=lease.lease_id, resumed_at=now)
        _log.info(
            "resumed dormant session after an operator unpause",
            chunk_id=lease.chunk_id,
            lease_id=lease.lease_id,
            epoch=lease.epoch,
            pid=pid,
        )

    def pause_park_settled(
        self, park: PausePark, elicitation: PendingElicitation | None, bindings: list[EnvBinding]
    ) -> PauseParkSettle:
        """``SETTLED`` (or ``CLEARED``) once nothing of the lease's is alive after `park_paused`'s interrupt —
        the worker's group and the elicitation the park names. Alive within the drain budget of
        ``parked_at``: left alone, no wake. Past it: SIGKILLed. A named elicitation that has exited
        books its ``judge`` usage, then clears — ``Judgement.collect``'s own order, both replays
        idempotent (``CLEARED``). An unnamed standing record is a usage-limit judge park's, left for its
        relaunch. ``elicitation`` and ``bindings`` are the tick's hoisted reads of this lease's
        in-flight elicitation, if any, and its chunk's bindings."""
        lease = self.lease
        past_deadline = pause_park_drain_expired(
            park, now=self.ctx.clock.now(), drain_seconds=self.ctx.config.shutdown_drain_seconds
        )
        if not self._owned_group_settled(
            pid=lease.pid, process_start_time=lease.process_start_time, pgid=lease.pgid, past_deadline=past_deadline
        ):
            return PauseParkSettle.UNSETTLED
        if not park_names_elicitation(park, elicitation) or elicitation is None:
            return PauseParkSettle.SETTLED
        if not self._owned_group_settled(
            pid=elicitation.pid,
            process_start_time=elicitation.process_start_time,
            pgid=elicitation.pgid,
            past_deadline=past_deadline,
        ):
            return PauseParkSettle.UNSETTLED
        if self._resolve_harness_for_usage_only(via="pause-park-elicitation-usage") is not None:
            output = self.ctx.elicitation_files.read(elicitation.output_path)
            self.ctx.usage.record_attempt(lease, bindings, judge_output=output)
        self.ctx.stores.elicitations.clear_elicitation(lease.lease_id, lease.epoch)
        self.ctx.elicitation_files.cleanup(lease.lease_id, lease.epoch, through_attempt=elicitation.relaunch_count)
        _log.info(
            "interrupted elicitation recorded and cleared under the pause park",
            chunk_id=lease.chunk_id,
            lease_id=lease.lease_id,
            epoch=lease.epoch,
        )
        return PauseParkSettle.CLEARED

    def _owned_group_settled(
        self, *, pid: int | None, process_start_time: str | None, pgid: int | None, past_deadline: bool
    ) -> bool:
        """True once this owned process and its group are gone. Alive within the budget:
        left alone. Alive past it: SIGKILLed through the shared liveness-checked kill, and
        settled once confirmed gone by the same LEADER-identity check — except when the
        leader already read dead going in, so only the identity-unguarded ``group_alive``
        was keeping this alive: past the kill, that alone never blocks settlement, the same
        fire-and-forget posture :class:`~winter_fleet.runner.lifecycle.shutdown_drain.ShutdownDrain`
        takes with its own survivors — a stray descendant the kill missed, or a pgid reused
        for something else entirely, both read alike, and neither may hold resume forever."""
        if pid is None or process_start_time is None:
            return True
        process = self.ctx.process
        if not owned_process_alive(process, pid=pid, process_start_time=process_start_time, pgid=pgid):
            return True
        if not past_deadline:
            return False
        leader_alive = process.is_alive(pid, process_start_time)
        kill_owned_process(process, pid=pid, process_start_time=process_start_time, pgid=pgid)
        orphan_session(self.ctx, self.lease, via="pause-park")
        _log.warning(
            "paused process outlived the interrupt budget — killed",
            chunk_id=self.lease.chunk_id,
            lease_id=self.lease.lease_id,
            pid=pid,
        )
        return True if not leader_alive else not process.is_alive(pid, process_start_time)

    def on_overload_backoff(self, fact: OverloadExit, *, brakes: RunnerBrakes) -> None:
        """No-op until ``fact.resume_after`` has passed, then resume the same
        lease/epoch/session in place — no retry consumed, no epoch bumped.

        Nothing is written on the no-op branch: ``resume_after`` is already durable, and
        `backing_off_facts` re-derives the same fact next tick. A worker generation wakes
        via `_wake` directly; a judge elicitation gets a fresh launch instead, mirroring
        :meth:`resume_judge_usage_limit_park` — its own turn already finished normally
        before the elicitation overloaded, so there is nothing to "continue" by message."""
        lease = self.lease
        now = self.ctx.clock.now()
        if not fact.due(now):
            return
        suppressed = Spawner(self.ctx).suppressed(
            start=StartKind.CONTINUATION,
            via="overload-backoff-resume",
            chunk_id=lease.chunk_id,
            lease_id=lease.lease_id,
            brakes=brakes,
        )
        if suppressed:
            return
        if fact.invocation_kind == "judge":
            self.resume_judge_overload_backoff(now, superseded_invocation=fact.invocation_identity)
            return
        bindings = self.ctx.stores.environments.bindings_for_chunk(lease.chunk_id)
        if not bindings or lease.session is None:
            _log.warning("backing-off chunk has no warm env/session — cannot resume", chunk_id=lease.chunk_id)
            return
        harness = self._resolve_harness(via="overload-backoff-resume")
        if harness is None:
            return
        # The overloaded generation's own usage — recorded before `_wake` mints the new one.
        self.ctx.usage.record_worker(lease, bindings)
        woke = self._wake(_OVERLOAD_BACKOFF_MESSAGE, bindings, harness=harness, at=now)
        if woke is None:
            return
        pid, _, _ = woke
        _log.info(
            "resumed a worker generation after a provider-overload backoff",
            chunk_id=lease.chunk_id,
            lease_id=lease.lease_id,
            epoch=lease.epoch,
            pid=pid,
        )

    def resume_judge_overload_backoff(self, now: datetime, *, superseded_invocation: str) -> None:
        """The judge half of :meth:`on_overload_backoff` — clear-then-relaunch, shaped like
        :meth:`resume_judge_usage_limit_park`."""
        lease = self.lease
        # Deferred: `judgement` imports `DormantSession` at module scope, so importing
        # `Judgement` back at module scope here would cycle.
        from winter_fleet.runner.lifecycle.judgement.judgement import Judgement

        judgement = Judgement.of(self.ctx, lease)
        if judgement is None:
            return  # hub unreachable — `resume_after` is durable; retry next tick
        if not judgement.current_launch_available():
            return
        if lease.session is not None:
            # The standing "judge" boundary is reused, not reopened: advance it past the overloaded
            # elicitation's own signal, or the fresh one's classification would re-read that
            # same signal off the transcript forever.
            generation = self.ctx.stores.liveness.lease_generation(lease.lease_id)
            binding = judgement.bindings[0] if judgement.bindings else None
            start_position, start_unreadable = self.ctx.resolve_boundary_start(
                lease.session,
                binding.workdir if binding else None,
                binding.workspace_id if binding else None,
                lease_id=lease.lease_id,
            )
            self.ctx.stores.invocation_boundaries.record_boundary_advance(
                lease_id=lease.lease_id,
                generation=generation,
                kind="judge",
                superseded_invocation=superseded_invocation,
                start_position=start_position,
                start_unreadable=start_unreadable,
                advanced_at=now,
            )
        judgement.resume()
        _log.info(
            "resumed a judge elicitation after a provider-overload backoff",
            chunk_id=lease.chunk_id,
            lease_id=lease.lease_id,
            epoch=lease.epoch,
        )

    def resume_judge_usage_limit_park(self, now: datetime, *, superseded_invocation: str) -> None:
        """Unpause a judge-usage-limit park: the worker's own turn already
        finished normally before its verdict elicitation hit the limit, so there is nothing
        left to "continue" — re-running `Judgement` mints a fresh elicitation instead of
        waking the worker with `UNPAUSE_MESSAGE`. The stale record is left for the launch to replace, not
        cleared first (pinned by `tests/unit/runner/lifecycle/judgement/test_elicitation_launch_collect.py`). The
        park-resume is recorded only AFTER the fresh elicitation is durably launched: if a crash lands between them,
        the lease is still pause-parked, so the next pass re-enters this same method rather than the ordinary
        exited-worker path re-classifying the same stale record and re-engaging the brake it was just cleared
        from."""
        lease = self.lease
        # Deferred: `judgement` imports `DormantSession` at module scope, so importing
        # `Judgement` back at module scope here would cycle.
        from winter_fleet.runner.lifecycle.judgement.judgement import Judgement

        judgement = Judgement.of(self.ctx, lease)
        if judgement is None:
            return  # hub unreachable — the park is durable; retry next tick
        if not judgement.current_launch_available():
            return
        if lease.session is not None:
            # The standing "judge" boundary is reused, not reopened: advance it past the limited
            # elicitation's own signal, or the fresh one's classification would re-read that
            # same signal off the transcript forever.
            generation = self.ctx.stores.liveness.lease_generation(lease.lease_id)
            binding = judgement.bindings[0] if judgement.bindings else None
            start_position, start_unreadable = self.ctx.resolve_boundary_start(
                lease.session,
                binding.workdir if binding else None,
                binding.workspace_id if binding else None,
                lease_id=lease.lease_id,
            )
            self.ctx.stores.invocation_boundaries.record_boundary_advance(
                lease_id=lease.lease_id,
                generation=generation,
                kind="judge",
                superseded_invocation=superseded_invocation,
                start_position=start_position,
                start_unreadable=start_unreadable,
                advanced_at=now,
            )
        judgement.resume()
        self.ctx.stores.pause.record_pause_park_resume(lease_id=lease.lease_id, resumed_at=now)
        _log.info(
            "resumed a judge-usage-limit park with a fresh elicitation",
            chunk_id=lease.chunk_id,
            lease_id=lease.lease_id,
            epoch=lease.epoch,
        )

    def _restart(self) -> None:
        """Kill any survivor, then resume the session under the same lease/epoch/session.

        Kill-first is what prevents two processes on one session — the epoch is not. The brake is
        checked **before the kill**: gating after would kill the survivor and leave it
        un-re-attached."""
        lease = self.lease
        if Spawner(self.ctx).suppressed(
            start=StartKind.CONTINUATION, via="resume", chunk_id=lease.chunk_id, lease_id=lease.lease_id
        ):
            return
        harness: IHarnessWorkerLifecycle | None = None
        if lease.session is not None:
            harness = self._resolve_harness(via="restart-resume")
            if harness is None:
                return
        now = self.ctx.clock.now()
        # Kill-first — never two processes on one session — via the shared, liveness-checked
        # kill: a stale/reused pid is never blindly signaled.
        kill_owned_process(
            self.ctx.process, pid=lease.pid, process_start_time=lease.process_start_time, pgid=lease.pgid
        )
        # The killed generation's turn is stopped before the resume prompts the same session.
        orphan_session(self.ctx, lease, via="restart-resume")
        _CP_RESUME_AFTER_KILL.reached()  # re-run kills the dead pid (no-op) then re-attaches
        bindings = self.ctx.stores.environments.bindings_for_chunk(lease.chunk_id)
        if not bindings or lease.session is None or harness is None:
            _log.warning(
                "marked lease has no warm env/session — abandoning", chunk_id=lease.chunk_id, lease_id=lease.lease_id
            )
            Attempt(self.ctx, lease).abandon(killed=True, via="resume")
            return
        # The crashed generation's own usage — recorded before `_wake` mints the new one.
        self.ctx.usage.record_worker(lease, bindings)
        woke = self._wake(_RESTART_MESSAGE, bindings, harness=harness, at=now)
        if woke is None:
            return
        pid, _, _ = woke
        self.ctx.stores.resume_intent.record_resume_clear(lease_id=lease.lease_id, cleared_at=now)
        _CP_RESUME_AFTER.reached()  # pid recorded, intent cleared — a crash here re-runs as a no-op
        _log.info(
            "resumed in-flight session after restart",
            chunk_id=lease.chunk_id,
            lease_id=lease.lease_id,
            epoch=lease.epoch,
            pid=pid,
        )

    def _resolve_harness(self, *, via: str) -> IHarnessWorkerLifecycle | None:
        """Resolve the recorded owner, deferring recovery or escalating an unresolvable owner.

        :meth:`park_on_ask` uses
        :meth:`_resolve_harness_for_usage_only` instead, since parking needs no harness at all."""
        lease = self.lease
        session = lease.session
        assert session is not None
        try:
            owners = self.ctx.harness_sets
            try:
                return self.ctx.harnesses.lifecycle(session.harness_id)
            except UnknownHarnessError:
                retained = owners.worker_for_lease(lease.lease_id) if owners is not None else None
                if retained is None:
                    raise
                return retained.registry.lifecycle(session.harness_id)
        except (UnknownHarnessError, UnavailableHarnessError) as exc:
            if self.awaiting_recovery():
                return None
            Attempt(self.ctx, lease).escalate_owner_unresolvable(session=session, exc=exc, via=via)
            return None

    def awaiting_recovery(self) -> bool:
        owners = self.ctx.harness_sets
        session = self.lease.session
        if owners is None or session is None:
            return False
        generation = self.ctx.stores.liveness.lease_generation(self.lease.lease_id)
        return owners.awaiting_recovery(WorkerInvocation(self.lease.lease_id, generation), session.harness_id)

    def _resolve_harness_for_usage_only(self, *, via: str) -> IHarnessWorkerLifecycle | None:
        """Resolve the dormant session's recorded owner, logging and returning ``None`` —
        never escalating, never raising — when it is unknown or unavailable."""
        lease = self.lease
        session = lease.session
        assert session is not None
        try:
            registry = self.ctx.harnesses_for_lease(lease.lease_id)
            return registry.lifecycle(session.harness_id)
        except (UnknownHarnessError, UnavailableHarnessError) as exc:
            _log.error(
                "dormant session usage record blocked by unavailable harness owner",
                via=via,
                chunk_id=lease.chunk_id,
                lease_id=lease.lease_id,
                harness_id=session.harness_id,
                detail=str(exc),
            )
            return None

    def _worker_boundary_already_open(self, generation: int) -> bool:
        """Whether some worker-starting kind (:data:`WORKER_STARTING_KINDS`) already opened
        its boundary at this generation — `_wake`'s own, self-determined guard against opening
        a second one alongside a nudge's own, even across a LATER, unrelated wake trigger
        reaching the same still-dormant lease."""
        return worker_boundary_open(
            self.ctx.stores.invocation_boundaries.open_boundaries_for_lease(self.lease.lease_id), generation
        )

    def _wake(
        self,
        message: str,
        bindings: list[EnvBinding],
        *,
        harness: IHarnessWorkerLifecycle,
        at: datetime | None = None,
        points: WakePoints = _RESUME_WAKE_POINTS,
        park_resume: ParkResume | None = None,
        transcript_drained: bool = False,
    ) -> tuple[int, datetime, int | None] | None:
        """Deliver ``message`` into the dormant session and record the new pid under the same
        lease, returning that pid with the instant it was stamped and the receipt seq — an omitted ``at`` reads the
        clock *after* the resume returns. ``harness`` is the caller's already-resolved owner, so
        this method can never be reached with an unresolvable one. Opens a `resume` boundary
        unless :meth:`_worker_boundary_already_open` finds one open already. ``points`` names the
        crash points it reaches; ``park_resume`` resumes that park and buffers its receipt in the pid
        record's own transaction, whose outbox ``seq`` comes back third (``None`` without one)."""
        lease = self.lease
        spawner = Spawner(self.ctx)
        if not spawner.route_matches(
            lease.chunk_id, [AcquiredEnvironment(b.environment_id, b.workdir) for b in bindings]
        ):
            return None
        session = lease.session
        assert session is not None
        generation = spawner.generation(lease.lease_id)
        owners = self.ctx.harness_sets
        origin_owner = owners.worker_for_lease(lease.lease_id) if owners is not None else None
        if not transcript_drained:
            self.drain_before_resume()
        if not self._worker_boundary_already_open(generation):
            binding = bindings[0] if bindings else None
            start_position, start_unreadable = self.ctx.resolve_boundary_start(
                session,
                binding.workdir if binding else None,
                binding.workspace_id if binding else None,
                lease_id=lease.lease_id,
            )
            self.ctx.stores.invocation_boundaries.record_boundary_open(
                lease_id=lease.lease_id,
                chunk_id=lease.chunk_id,
                node_id=lease.node_id,
                epoch=lease.epoch,
                generation=generation,
                kind="resume",
                start_position=start_position,
                start_unreadable=start_unreadable,
                opened_at=at if at is not None else self.ctx.clock.now(),
            )
            points.boundary_recorded()
        # The version is observed BEFORE the resume, the same as a fresh spawn
        # (src/winter_fleet/runner/lifecycle/spawn.py): a hung or failing probe must never run after the worker is
        # already live and unrecorded.
        spawn_cwd = SpawnCwd.of_session(self.ctx.workspaces.spawn_root(bindings[0].workspace_id), bindings[0].workdir)
        invocation = WorkerInvocation(lease.lease_id, generation)
        selected = None
        if owners is not None:
            if session.harness_id not in self.ctx.harnesses.known_harnesses and origin_owner is not None:
                selected = owners.retain_for(invocation, WorkerInvocation(lease.lease_id, generation - 1))
            else:
                selected = owners.retain(invocation)
            try:
                harness = selected.registry.lifecycle(session.harness_id)
            except BaseException:
                owners.release(invocation)
                raise
        try:
            settings = harness.launch_settings(
                lease.resolved_model, lease.resolved_effort, lease.resolved_compaction_window
            )
            origin = (
                origin_owner.registry.lifecycle(session.harness_id).launch_settings(
                    lease.resolved_model, lease.resolved_effort, lease.resolved_compaction_window
                )
                if origin_owner is not None
                else None
            )
            # `generation` is the one this wake launches; the session being resumed ran under the one before.
            stamp = self.ctx.stores.liveness.spawn_settings(lease.lease_id, generation - 1)
            settings = settings.resumed(origin, stamp.transcripts_root if stamp is not None else None)
            settings = settings.for_step(marked=self.ctx.flags.marks_sessions())
            resumed, version = spawner.launching(
                session.harness_id,
                harness.observe_version,
                lambda: harness.resume_with_message(
                    spawn_cwd,
                    session.session_id,
                    message,
                    stdout_path=spawner.stdout_path(lease.lease_id),
                    preamble=spawner.preamble(lease, bindings),
                    chunk_id=lease.chunk_id,
                    session_settings=settings,
                ),
                selected=selected,
            )
        except BaseException:
            if owners is not None:
                owners.release(invocation)
            raise
        points.launched()  # the process exists; nothing about it is durable yet
        stamped = at if at is not None else self.ctx.clock.now()
        assert lease.session is not None
        try:
            receipt_seq: int | None = None
            # The woken pid, its generation's transcript segment and any answered park's resume and receipt
            # commit as one: a crash before it leaves the park open for a single re-wake, never resumed with
            # no worker; after it, the park reads resumed and the pid owned.
            with self.ctx.stores.transactions.begin() as unit:
                transaction = unit.lock_set(leases=[lease.lease_id])
                spawned = self.ctx.stores.liveness.record_spawn(
                    lease.lease_id,
                    pid=resumed.pid,
                    # The launcher's own recorded start time — never re-probed a second
                    # time here, which would race a pid-reuse window opening after it.
                    process_start_time=resumed.process_start_time,
                    # The launcher's own recorded group — carried through, never inferred
                    # as `pgid=pid` at this call site.
                    pgid=resumed.pgid,
                    session=lease.session,  # unchanged — same concrete session under the same lease
                    spawned_at=stamped,
                    harness_version=version,
                    host_settings_revision=self.ctx.config.host_settings_revision,
                    runner_settings_revision=self.ctx.config.runner_settings_revision,
                    transcripts_root=settings.transcript_root or None,
                    transaction=transaction,
                )
                self.ctx.stores.transcript_ledger.open_transcript_segment(
                    chunk_id=lease.chunk_id,
                    node_id=lease.node_id,
                    epoch=lease.epoch,
                    generation=spawned,
                    lease_id=lease.lease_id,
                    stamped_at=stamped,
                    session=lease.session,
                    spawn_cwd=spawn_cwd,
                    continues_session=True,
                    model=lease.resolved_model,
                    effort=lease.resolved_effort,
                    transaction=transaction,
                )
                if park_resume is not None:
                    receipt_seq = self.ctx.stores.asks.record_answer_resume(
                        park_resume,
                        lease_id=lease.lease_id,
                        chunk_id=lease.chunk_id,
                        resumed_at=stamped,
                        transaction=transaction,
                    )
        except BaseException:
            # A plain raise here never disarms the trampoline on its own — kill it
            # explicitly instead (`Spawner.spawn`'s own guard, mirrored here).
            try:
                self.ctx.process.kill_group(resumed.pgid)
                orphan_session(self.ctx, lease, via="resume-record-failed")
            finally:
                if owners is not None:
                    owners.release(invocation)
            raise
        points.recorded()  # ownership durable; not yet disarmed
        # Disarm only now this record is durable — a later REAP/ADVANCE pass can
        # re-adopt this exact process past here.
        try:
            resumed.confirm_durable()
        except BaseException:
            try:
                self.ctx.process.kill_group(resumed.pgid)
            finally:
                if owners is not None:
                    owners.release(invocation)
            raise
        if owners is not None:
            previous = WorkerInvocation(lease.lease_id, generation - 1)
            if owners.find(previous) is not None:
                owners.release(previous)
        if self.ctx.events is not None:
            # Same 'spawned' cause the fresh-spawn path publishes (src/winter_fleet/runner/lifecycle/spawn.py) — a
            # resumed session's own flip back to a live pid is exactly as un-announced otherwise.
            self.ctx.events.publish_lease_changed(
                lease.lease_id,
                lease.chunk_id,
                cause="spawned",
            )
        return resumed.pid, stamped, receipt_seq

    def drain_before_resume(self) -> None:
        """Best-effort drain before a new spawn finalizes the old segment."""
        try:
            TranscriptPump(self.ctx).pump_lease(
                self.lease.lease_id,
                deadline=self.ctx.clock.now() + timedelta(seconds=PUMP_LEASE_MAX_SECONDS),
            )
        except Exception:
            _log.exception("transcript pump failed ahead of resume — resuming anyway", lease_id=self.lease.lease_id)
