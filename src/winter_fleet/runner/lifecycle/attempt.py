"""How a minted lease ends: the five terminal moves, and the closure each records."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Literal, Protocol

from winter_fleet.foundation.crash import crashpoint
from winter_fleet.foundation.escalation_causes import EscalationCause
from winter_fleet.foundation.event_log import EventLogKind
from winter_fleet.foundation.fact_kinds import ESCALATION_RECORDED, EVENT_RECORDED
from winter_fleet.foundation.leases import LeaseClosureReason
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.runner_event_types import LeaseChangeCause
from winter_fleet.foundation.trace_ids import StepKey, step_root
from winter_fleet.runner.environments.repository import EnvBinding
from winter_fleet.runner.harness.adapter import IHarnessWorkerLifecycle
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.harness.registry import UnavailableHarnessError, UnknownHarnessError
from winter_fleet.runner.hub.client import ChunkEndedError, ChunkNotFoundError, HubClientError
from winter_fleet.runner.hub.identity import live_runner_name
from winter_fleet.runner.hub.outbound import OutboundFacts
from winter_fleet.runner.hub.outbound_buffer import escalation_payload, event_payload
from winter_fleet.runner.leases.closure import (
    HARNESS_VERSION_REFUSED,
    NO_ACCEPTABLE_HARNESS_MINT,
    SCRATCH_REFUSED,
    SHELL_QUARANTINED,
)
from winter_fleet.runner.leases.model import Lease, ShellAttempt
from winter_fleet.runner.leases.record import ClosureFact
from winter_fleet.runner.lifecycle.guarded_env_release import release_held
from winter_fleet.runner.lifecycle.model import (
    FailureMove,
    InPlaceEscalationMove,
    chunk_paused,
    failure_move,
    in_place_escalation_move,
    owner_unresolvable_closure,
    routed_away,
    shell_retry_still_owned,
)
from winter_fleet.runner.lifecycle.orphan import orphan_session
from winter_fleet.runner.lifecycle.recovery_decisions import unspawned_release_safe
from winter_fleet.runner.lifecycle.registration import registered_runner_id
from winter_fleet.runner.lifecycle.session import SkippedHarness
from winter_fleet.runner.lifecycle.shell_runs import cancel_shell
from winter_fleet.runner.lifecycle.spawn import Environments, LaunchVersionRefusedError, SpawnContext, Spawner
from winter_fleet.runner.lifecycle.takeover import EscalationCommands, resolve_resume_command
from winter_fleet.runner.process.owned_process import interrupt_owned_process, kill_owned_process
from winter_fleet.runner.process.worker_scratch import ScratchOwnershipMismatchError
from winter_fleet.runner.throttle.pause import USAGE_LIMIT_PARK_CAUSE
from winter_fleet.runner.transcripts.transcript_pump import PUMP_LEASE_MAX_SECONDS, TranscriptPump

_log = get_logger("winter_fleet.runner.loop")

# ABANDON — the reassigned/detached release, in two windows. Release runs BEFORE the closure so
# the still-active lease stays the handle recovery re-derives the idempotent abandon from.
_CP_ABANDON_AFTER_KILL = crashpoint(
    "abandon.after-kill.before-release", "detached worker killed; environments not yet released"
)
_CP_ABANDON_AFTER_RELEASE = crashpoint(
    "abandon.after-release.before-closure", "environments released; the lease's closure not yet recorded"
)

# PAUSE — the per-chunk pause park: interrupted, claim kept; RESUME's re-run re-signals only a live group.
_CP_PAUSE_PARK_AFTER_INTERRUPT = crashpoint(
    "pause.after-interrupt.before-park", "paused worker interrupted; pause-park not yet durable"
)

# PREEMPT — the operator restart's teardown (#370). Between the kill and the closure the lease
# is active behind a dead pid; the hub's fence is what makes the next PULL re-derive the move.
_CP_PREEMPT_AFTER_KILL = crashpoint(
    "preempt.after-kill.before-closure", "restarted chunk's worker killed; the preempted closure not yet durable"
)

# ESCALATE — the one escalating close every escalation site goes through. The payload is
# composed from reads still valid before the close, so the closure, its event, and its
# `escalation.recorded` fact commit in one transaction: a crash on either side of it leaves
# either an open lease the next pass re-escalates, or a durable escalation.
_CP_ESCALATE_AFTER_COMPOSE = crashpoint(
    "escalate.after-compose.before-close", "escalation payload composed; the escalating closure not yet durable"
)
# After the closing transaction commits: the closure, its event, and its escalation are all
# durable; the inline resume-intent clear the owner-unresolvable and no-acceptable-harness
# sites ask for is not yet written (the other sites write nothing further).
_CP_ESCALATE_AFTER_CLOSE = crashpoint(
    "escalate.after-close.before-resume-clear",
    "escalating closure and its escalation durable; the resume-intent clear not yet written",
)

#: The classification each :meth:`Attempt.fail` branch surfaces. The
#: locally-paused defer branch surfaces nothing — a deferral is not an outcome.
_ATTEMPT_FAILED: EventLogKind = "attempt-failed"
_WORKER_LOST: EventLogKind = "worker-lost"
_ATTEMPT_ABANDONED: EventLogKind = "attempt-abandoned"

#: Surfaced when an existing session's recorded harness owner cannot be dispatched to.
_OWNER_UNRESOLVABLE: EventLogKind = "owner-unresolvable"

#: Surfaced when a changed harness version refused a launch and its one relaunch.
_HARNESS_VERSION_CHANGED: EventLogKind = "harness-version-changed"
_SCRATCH_DIRECTORY_REFUSED: EventLogKind = "scratch-directory-refused"

#: Surfaced when a fresh mint's every acceptable harness is unknown, unavailable, or resolves no authored tier.
_NO_ACCEPTABLE_HARNESS: EventLogKind = "no-acceptable-harness"


class AttemptContext(SpawnContext, Protocol): ...


@dataclass(frozen=True)
class Attempt:
    """One minted lease, and the moves that end it — fail (which requeues or escalates),
    abandon, park on an operator pause, and preempt on an operator restart. Each records its
    own closure."""

    ctx: AttemptContext
    lease: Lease
    #: The runner's brake as the caller already read it; ``None`` reads it fresh.
    braked: bool | None = None
    #: A sweep's None is known absence. Only single-lease callers need to load the journal.
    journal: ShellAttempt | None | Literal["unread"] = "unread"

    def _shell(self) -> ShellAttempt | None:
        if self.journal != "unread":
            return self.journal
        if self.lease.pid is not None:
            return None
        return self.ctx.stores.lease_record.shell_attempts([self.lease.lease_id]).get(self.lease.lease_id)

    def _kill_process(self) -> None:
        """Best-effort teardown of this lease's own worker process — the shared,
        liveness-checked, pgid-preferring kill (:func:`kill_owned_process`) every owned-process
        teardown in the runner loop reaches through, rather than each reimplementing its own
        liveness check."""
        lease = self.lease
        kill_owned_process(
            self.ctx.process, pid=lease.pid, process_start_time=lease.process_start_time, pgid=lease.pgid
        )

    def _tear_down(self, *, kill_worker: bool = True) -> None:
        """Kill the closing lease's worker, unless its caller already has, and its in-flight elicitation, then orphan
        the session both ran on: a turn that outlives its process is stopped once nothing can prompt it again."""
        if self._shell() is not None:
            return
        if kill_worker:
            self._kill_process()
        judge = self.ctx.stores.elicitations.in_flight_elicitation(self.lease.lease_id, self.lease.epoch) is not None
        self._kill_in_flight_elicitation()
        orphan_session(self.ctx, self.lease, via="close", judge=judge)

    def reject_shell(
        self, *, via: str, reason: LeaseChangeCause = LeaseClosureReason.FAILED
    ) -> Literal["paused"] | None:
        """Only a failure on the same live visit spends an attempt; unreadable ownership waits."""
        runner = registered_runner_id(self.ctx.identity)
        if runner is None:
            return
        try:
            view = self.ctx.chunk_views.get(self.lease.chunk_id)
        except ChunkNotFoundError:
            self.abandon(via=via)
            return
        except HubClientError:
            return
        if view.route_runner_id != runner:
            self.abandon(via=via)
            return
        if chunk_paused(view):
            return "paused"
        journal = self._shell()
        route_id = journal.route_id if journal else None
        if not route_id or not shell_retry_still_owned(view, self.lease, runner_id=runner, route_id=route_id):
            self.close(LeaseClosureReason.PREEMPTED, self.ctx.clock.now())
        else:
            self.fail(reason=reason, via=via)
        return None

    def fail(self, *, reason: LeaseChangeCause, via: str, detail: str | None = None) -> None:
        """Close a failed attempt, then abandon, retry, defer, or escalate per :func:`failure_move`.

        ``detail`` names the specific failure on the surfaced event and escalation.
        """
        lease = self.lease
        why = f"{reason}, via {via}" + (f"; {detail}" if detail else "")
        now = self.ctx.clock.now()
        shell = self._shell() is not None
        if not shell:
            self._tear_down()  # best-effort hygiene; the epoch fence is the guarantee
        # Best-effort: a worker that never crashed to stderr wrote no tail, the ordinary case.
        tail = "" if shell else self.ctx.worker_files.stderr_tail(lease)

        # attempt_count includes this lease, and a first attempt is not a retry.
        retried = self.ctx.stores.lease_record.attempt_count(lease.chunk_id, lease.node_id) - 1
        owner_block = None if shell else self._owner_block()
        move = failure_move(
            retried=retried,
            retries_max=lease.retries_max,
            owner_blocked=owner_block is not None,
            detached=self.detached(),
            braked=self._braked(),
        )
        if move is FailureMove.ABANDON:
            # Emitted HERE rather than in `abandon`, which the ordinary detach sweep also
            # reaches and which must stay silent.
            OutboundFacts(self.ctx).event(
                kind=_ATTEMPT_ABANDONED,
                chunk_id=lease.chunk_id,
                lease_id=lease.lease_id,
                node_name=lease.node_name,
                message=f"attempt abandoned — chunk reassigned ({why})",
                detail=self._detail(reason, via, tail, detail),
                at=now,
            )
            self.abandon(killed=True, via=via)
            return
        if move is FailureMove.RETRY:
            # Retry: enqueued ATOMICALLY with the closure it describes.
            self.close(
                reason,
                now,
                self._event(
                    _ATTEMPT_FAILED,
                    f"attempt failed, retrying — {reason} (via {via})" + (f" — {detail}" if detail else ""),
                    reason,
                    via,
                    tail,
                    detail,
                ),
            )
            self.requeue()
            return
        if move is FailureMove.DEFER:
            # Deliberate deferral, not a surfaced failure — emit nothing.
            _log.info(
                "escalation deferred — locally paused",
                runner_name=self.ctx.config.runner_name,
                via=via,
                chunk_id=lease.chunk_id,
                lease_id=lease.lease_id,
            )
            return
        if move is FailureMove.ESCALATE_OWNER_UNRESOLVABLE and owner_block is not None:
            # The precedence already ran above for this lease, so this calls the actual close
            # directly rather than re-checking it via the public precedence gate.
            session, exc = owner_block
            self._escalate_owner_unresolvable(session=session, exc=exc, via=via)
            return
        self.close_escalated(
            now,
            cause=EscalationCause.RETRIES_EXHAUSTED,
            detail=f"retries {retried} of {lease.retries_max} used; last failure: {reason} (via {via})"
            + (f"; {detail}" if detail else ""),
            event=self._event(_WORKER_LOST, f"worker lost — retries exhausted ({why})", reason, via, tail, detail),
        )

    def recover_shell_retry(self, route_id: str) -> bool:
        """A failed closure is itself the retry intent until the next mint consumes it."""
        runner = registered_runner_id(self.ctx.identity)
        if runner is None:
            return True
        try:
            view = self.ctx.chunk_views.get(self.lease.chunk_id)
        except ChunkNotFoundError:
            return False
        except HubClientError:
            return True
        if not shell_retry_still_owned(view, self.lease, runner_id=runner, route_id=route_id):
            return False
        if not self._braked():
            replace(self, journal=ShellAttempt("closed", route_id, None)).requeue()
        return True

    def requeue(self) -> None:
        """Re-attempt the node in the same environments — new session, new lease, fresh epoch.

        The prior attempt's lease is already closed before this runs, so a 404 here leaves no
        active lease behind for any later sweep to clean up — the binding would be held
        forever. It is therefore released here rather than retried."""
        lease = self.lease
        bindings = self.ctx.stores.environments.bindings_for_chunk(lease.chunk_id)
        if not bindings:
            _log.warning("requeue with no bound env — cannot re-spawn", chunk_id=lease.chunk_id)
            return
        if not Spawner(self.ctx).route_matches(lease.chunk_id, Environments(bindings).acquired):
            return
        journal = self._shell()
        shell = journal is not None
        if journal is not None:
            route_id = journal.route_id
            runner_id = registered_runner_id(self.ctx.identity)
            try:
                view = self.ctx.chunk_views.get(lease.chunk_id)
            except HubClientError:
                return
            if (
                not runner_id
                or not route_id
                or not shell_retry_still_owned(view, lease, runner_id=runner_id, route_id=route_id)
            ):
                return
        try:
            with self.ctx.tracer.under(step_root(StepKey.attempt(lease.chunk_id, lease.epoch))):
                envelope = self.ctx.hub.get_envelope(lease.chunk_id)  # idempotent re-read
        except (ChunkNotFoundError, ChunkEndedError):
            _log.warning("hub reports chunk unknown at requeue — releasing envs", chunk_id=lease.chunk_id)
            self._release_environments()
            return
        except HubClientError:
            return  # the closed attempt is durable; FILL/ADVANCE re-drives next tick
        _log.info("requeuing at node", chunk_id=lease.chunk_id, node=lease.node_name)
        if shell:
            if (
                envelope.node.mode == "shell"
                and envelope.node.node_id == lease.node_id
                and envelope.graph_id == lease.graph_id
                and envelope.epoch <= lease.epoch
            ):
                Spawner(self.ctx).spawn(lease.chunk_id, envelope, Environments(bindings).acquired, via="requeue")
            return
        # A retry mints a new session, but stays under the failed lease's own mint owner —
        # carried even when that mint never reached spawn-return — while the envelope still
        # admits it (a membership check, not resolvability: `_owner_block` already ran that half).
        Spawner(self.ctx).spawn_carrying_owner(
            lease.chunk_id,
            envelope,
            Environments(bindings).acquired,
            via="requeue",
            carried_owner=lease.harness_id,
        )

    def close_escalated(
        self,
        at: datetime,
        *,
        cause: EscalationCause,
        detail: str,
        event: dict[str, object] | None = None,
        closure_reason: str | None = None,
        clear_resume_intent: bool = False,
    ) -> None:
        """Close this lease ``escalated`` and park the chunk needs-human at the hub, envs held for
        takeover — the one escalating close every escalation site goes through.

        The escalation payload is composed first, from reads still valid while the lease is open,
        so the closure, its optional ``event``, and the ``escalation.recorded`` fact commit in one
        transaction, in that buffer order. An unresolvable owner cannot un-escalate it — it only
        costs the takeover command, which the "no takeover command" branch below covers.
        ``clear_resume_intent`` resolves the lease's resume intent inline once the close is durable."""
        lease = self.lease
        escalation, takeover, wrapped = self._compose_escalation(cause=cause, detail=detail)
        _CP_ESCALATE_AFTER_COMPOSE.reached()
        self.close(
            LeaseClosureReason.ESCALATED,
            at,
            event,
            closure_reason=closure_reason,
            escalation_cause=cause,
            escalation=escalation,
        )
        _CP_ESCALATE_AFTER_CLOSE.reached()
        if clear_resume_intent:
            # Resolved inline, same as `abandon`/`park_paused`/`preempt` — escalated is a third
            # resolution `record_resume_clear` closes here, not a fourth pending state.
            self.ctx.stores.resume_intent.record_resume_clear(lease_id=lease.lease_id, cleared_at=at)
        _log.info(
            "escalated to needs-human",
            cause=str(cause),
            detail=detail,
            chunk_id=lease.chunk_id,
            takeover=takeover,
            wrapped=wrapped,
        )

    def _compose_escalation(self, *, cause: EscalationCause, detail: str) -> tuple[dict[str, object], str, str]:
        """The ``escalation.recorded`` payload, with the raw and wrapped takeover commands it
        carries — read-only, so it runs before the escalating close."""
        lease = self.lease
        bindings = self.ctx.stores.environments.bindings_for_chunk(lease.chunk_id)
        session = lease.session
        harness = self._resolve_harness(session, via="escalate") if session is not None else None
        resume = resolve_resume_command(
            session=session,
            bindings=bindings,
            harness=harness,
            model=lease.resolved_model,
            effort=lease.resolved_effort,
            workspace_root=self.ctx.workspaces.spawn_root(bindings[0].workspace_id if bindings else None),
        )
        commands = EscalationCommands.compose(
            lease.chunk_id,
            resume=resume,
            runner_dir=self.ctx.config.runner_dir,
            runner=live_runner_name(self.ctx.identity, self.ctx.config.runner_name),
        )
        takeover = commands.resume
        wrapped = commands.wrapped or ""
        if not takeover:
            # No session, released bindings, or an unresolvable owner all compose nothing; the
            # logged fields say which (`blizzard-context:/domain/humans/escalation.md` §What each origin carries).
            _log.warning(
                "escalating with no takeover command",
                chunk_id=lease.chunk_id,
                lease_id=lease.lease_id,
                has_session=lease.session_id is not None,
                bound_envs=len(bindings),
                harness_unresolved=session is not None and harness is None,
            )
        payload = escalation_payload(
            lease,
            takeover=takeover,
            wrapped_takeover=wrapped,
            cause=cause,
            detail=detail,
            route_token=self.ctx.stores.tokens.route_token(lease.chunk_id),
        )
        return payload, takeover, wrapped

    def escalate_owner_unresolvable(
        self, *, session: SessionReference, exc: UnknownHarnessError | UnavailableHarnessError, via: str
    ) -> None:
        """Escalate this still-OPEN lease in place because its recorded owner cannot be
        dispatched to right now — no other runner can resume this exact session. Takes the
        same detached/paused precedence :meth:`fail` takes ahead of its own exhausted-retries
        escalation."""
        lease = self.lease
        now = self.ctx.clock.now()
        move = in_place_escalation_move(detached=self.detached(), braked=self._braked())
        if move is InPlaceEscalationMove.ABANDON:
            OutboundFacts(self.ctx).event(
                kind=_ATTEMPT_ABANDONED,
                chunk_id=lease.chunk_id,
                lease_id=lease.lease_id,
                node_name=lease.node_name,
                message=f"attempt abandoned — chunk reassigned (owner unresolvable, via {via})",
                detail={"via": via, "harness_id": session.harness_id},
                at=now,
            )
            self.abandon(via=via)
            return
        if move is InPlaceEscalationMove.DEFER:
            # Deliberate deferral, not a surfaced escalation (mirrors `fail`'s own defer) — the
            # lease stays open, untouched, for a later pass once the pause lifts.
            _log.info(
                "owner-unresolvable escalation deferred — locally paused",
                runner_name=self.ctx.config.runner_name,
                via=via,
                chunk_id=lease.chunk_id,
                lease_id=lease.lease_id,
            )
            return
        self._escalate_owner_unresolvable(session=session, exc=exc, via=via)

    def _escalate_owner_unresolvable(
        self, *, session: SessionReference, exc: UnknownHarnessError | UnavailableHarnessError, via: str
    ) -> None:
        """The actual close: :meth:`escalate_owner_unresolvable`'s own body, reached once its
        detached/paused precedence has cleared. The escalating close carries its escalation, so
        a crash right after leaves nothing to redo — the next pass reads a closed lease."""
        lease = self.lease
        now = self.ctx.clock.now()
        self._tear_down()  # best-effort hygiene; nothing is live behind it
        closure = owner_unresolvable_closure(lease, unavailable=isinstance(exc, UnavailableHarnessError))
        status = closure.owner_status
        message = f"escalated — recorded harness owner {status} ({session.harness_id!r}, via {via})"
        event: dict[str, object] = event_payload(
            kind=_OWNER_UNRESOLVABLE,
            chunk_id=lease.chunk_id,
            lease_id=lease.lease_id,
            node_name=lease.node_name,
            message=message,
            detail={"via": via, "harness_id": session.harness_id, "owner_status": status},
        )
        self.close_escalated(
            now,
            cause=EscalationCause.OWNER_UNRESOLVABLE,
            detail=f"recorded harness owner {session.harness_id!r} is {status} (via {via})",
            event=event,
            closure_reason=closure.closure_reason,
            clear_resume_intent=True,
        )

    def escalating_refused_launch(self, launch: Callable[[], None], *, via: str) -> bool:
        """Run one lease's launch-bearing ``launch``; a refusal from a changed harness version escalates this lease
        alone under ``via`` and returns True, so the caller's pass goes on to the rest; False when none was refused.
        A scratch directory this lease does not own refuses its launch the same way."""
        try:
            launch()
        except LaunchVersionRefusedError as exc:
            self.escalate_harness_version_refused(exc, via=via)
            return True
        except ScratchOwnershipMismatchError as exc:
            self.escalate_scratch_mismatch(exc, via=via)
            return True
        return False

    def escalate_scratch_mismatch(self, exc: ScratchOwnershipMismatchError, *, via: str) -> None:
        """Escalate this still-OPEN lease in place because its scratch path holds a directory it does not own, which
        no relaunch can change. Spends no retry: nothing launched. Takes the same detached/paused precedence as
        :meth:`escalate_owner_unresolvable`."""
        lease = self.lease
        move = in_place_escalation_move(detached=self.detached(), braked=self._braked())
        if move is InPlaceEscalationMove.ABANDON:
            OutboundFacts(self.ctx).event(
                kind=_ATTEMPT_ABANDONED,
                chunk_id=lease.chunk_id,
                lease_id=lease.lease_id,
                node_name=lease.node_name,
                message=f"attempt abandoned — chunk reassigned (scratch directory refused, via {via})",
                detail={"via": via, "directory": str(exc.path)},
                at=self.ctx.clock.now(),
            )
            self.abandon(via=via)
            return
        if move is InPlaceEscalationMove.DEFER:
            _log.info(
                "scratch-mismatch escalation deferred — locally paused",
                runner_name=self.ctx.config.runner_name,
                via=via,
                chunk_id=lease.chunk_id,
                lease_id=lease.lease_id,
            )
            return
        self._tear_down()  # best-effort hygiene; the refusal came before anything started
        event: dict[str, object] = event_payload(
            kind=_SCRATCH_DIRECTORY_REFUSED,
            chunk_id=lease.chunk_id,
            lease_id=lease.lease_id,
            node_name=lease.node_name,
            message=f"escalated — scratch directory {exc.path} is not this lease's (via {via})",
            detail={"via": via, "directory": str(exc.path)},
        )
        self.close_escalated(
            self.ctx.clock.now(),
            cause=EscalationCause.SCRATCH_DIRECTORY_REFUSED,
            detail=f"{exc} — move or delete that directory, then requeue (via {via})",
            event=event,
            closure_reason=SCRATCH_REFUSED,
            clear_resume_intent=True,
        )

    def escalate_harness_version_refused(self, exc: LaunchVersionRefusedError, *, via: str) -> None:
        """Escalate this still-OPEN lease in place because a changed harness version refused its launch and the one
        relaunch :meth:`Spawner.launching` made on the version just observed. Spends no retry: nothing launched, and
        another launch could only be refused again until the runner restarts. Takes the same detached/paused
        precedence as :meth:`escalate_owner_unresolvable`."""
        lease = self.lease
        move = in_place_escalation_move(detached=self.detached(), braked=self._braked())
        if move is InPlaceEscalationMove.ABANDON:
            OutboundFacts(self.ctx).event(
                kind=_ATTEMPT_ABANDONED,
                chunk_id=lease.chunk_id,
                lease_id=lease.lease_id,
                node_name=lease.node_name,
                message=f"attempt abandoned — chunk reassigned (harness version refused, via {via})",
                detail={"via": via, "harness_id": exc.harness_id},
                at=self.ctx.clock.now(),
            )
            self.abandon(via=via)
            return
        if move is InPlaceEscalationMove.DEFER:
            # Deliberate deferral, as `escalate_owner_unresolvable`'s: the lease stays open for a later pass.
            _log.info(
                "harness-version escalation deferred — locally paused",
                runner_name=self.ctx.config.runner_name,
                via=via,
                chunk_id=lease.chunk_id,
                lease_id=lease.lease_id,
            )
            return
        self._escalate_harness_version_refused(exc, via=via)

    def _escalate_harness_version_refused(self, exc: LaunchVersionRefusedError, *, via: str) -> None:
        """The actual close, once :meth:`escalate_harness_version_refused`'s precedence has cleared — unspent under
        its own reason, with or without a session, and with the resume intent resolved inline so nothing on this
        lease launches again."""
        lease = self.lease
        now = self.ctx.clock.now()
        self._tear_down()  # best-effort hygiene; the refusal came before anything started
        detail = f"{exc.refusal} — restart the runner on a supported release, then requeue (via {via})"
        event: dict[str, object] = event_payload(
            kind=_HARNESS_VERSION_CHANGED,
            chunk_id=lease.chunk_id,
            lease_id=lease.lease_id,
            node_name=lease.node_name,
            message=f"escalated — harness {exc.harness_id!r} version refused the launch (via {via})",
            detail={"via": via, "harness_id": exc.harness_id, "refusal": exc.refusal},
        )
        self.close_escalated(
            now,
            cause=EscalationCause.HARNESS_VERSION_CHANGED,
            detail=detail,
            event=event,
            closure_reason=HARNESS_VERSION_REFUSED,
            clear_resume_intent=True,
        )

    def escalate_no_acceptable_harness(
        self, *, attempted: Sequence[str], skipped: Sequence[SkippedHarness], via: str
    ) -> None:
        """Escalate this owner-less, never-spawned lease because no acceptable harness could
        serve the mint — reached alike from a fresh mint's exhausted selection and from
        :meth:`requeue`'s membership guard. Never an open lease, so no pid to kill."""
        lease = self.lease
        now = self.ctx.clock.now()
        message = f"escalated — no acceptable harness could serve this mint (via {via})"
        event: dict[str, object] = event_payload(
            kind=_NO_ACCEPTABLE_HARNESS,
            chunk_id=lease.chunk_id,
            lease_id=lease.lease_id,
            node_name=lease.node_name,
            message=message,
            detail={
                "via": via,
                "attempted": list(attempted),
                "skipped": [{"harness_id": s.harness_id, "reason": s.reason} for s in skipped],
            },
        )
        tried = ", ".join(f"{s.harness_id}: {s.reason}" for s in skipped) or "none skipped"
        # Same resolve-inline shape as `_escalate_owner_unresolvable`.
        self.close_escalated(
            now,
            cause=EscalationCause.NO_ACCEPTABLE_HARNESS,
            detail=f"attempted {', '.join(attempted) or 'none'} — {tried} (via {via})",
            event=event,
            closure_reason=NO_ACCEPTABLE_HARNESS_MINT,
            clear_resume_intent=True,
        )

    def quarantine_shell(self, reason: str = "Shell supervisor cleanup unproven") -> None:
        """The escalating closure is also the durable hold on the suspect environment."""
        self.close_escalated(
            self.ctx.clock.now(),
            cause=EscalationCause.RETRIES_EXHAUSTED,
            detail=f"{reason}; workspace quarantined",
            closure_reason=SHELL_QUARANTINED,
        )

    def abandon(self, *, killed: bool = False, via: str) -> None:
        """Release a chunk the hub reassigned, detached, or no longer knows about —
        reached from restart-resume or a live tick.

        No epoch bump and no requeue — the work is not this runner's any more. The lease closes
        ``released``, and any open ask park is retired alongside."""
        lease = self.lease
        now = self.ctx.clock.now()
        if not cancel_shell(self.ctx, lease):
            return
        self._tear_down(kill_worker=not killed)
        _CP_ABANDON_AFTER_KILL.reached()  # recovery is the next tick's re-scan
        if not self._release_environments(check_ownership=lease.pid is None):
            return
        _CP_ABANDON_AFTER_RELEASE.reached()  # re-run releases nothing more, then records the closure
        park = self.ctx.stores.asks.open_park(lease.lease_id)
        if park is not None:
            self.ctx.stores.asks.record_park_resume(
                lease_id=lease.lease_id, question_id=park.question_id, resumed_at=now
            )
        self.close(LeaseClosureReason.RELEASED, now)
        self.ctx.stores.resume_intent.record_resume_clear(lease_id=lease.lease_id, cleared_at=now)
        _log.info(
            "abandoned reassigned/detached/unknown chunk", chunk_id=lease.chunk_id, lease_id=lease.lease_id, via=via
        )

    def park_paused(self, *, via: str) -> None:
        """Interrupt a paused chunk's worker and park its lease — the claim is **kept**: the
        inverse of :meth:`abandon`, nothing released, closed, bumped, or minted, no retry consumed. Multi-tick:
        this only SIGINTs the worker's and any in-flight elicitation's groups, then records the
        park naming that elicitation; ``DormantSession.on_unpause`` finishes the teardown on later ticks — a
        survivor is SIGKILLed only past ``shutdown_drain_seconds`` from ``parked_at`` — so the envelope survives."""
        lease = self.lease
        now = self.ctx.clock.now()
        interrupt_owned_process(
            self.ctx.process, pid=lease.pid, process_start_time=lease.process_start_time, pgid=lease.pgid
        )
        elicitation = self.ctx.stores.elicitations.in_flight_elicitation(lease.lease_id, lease.epoch)
        interrupted_elicitation_id: int | None = None
        if elicitation is not None:
            interrupt_owned_process(
                self.ctx.process,
                pid=elicitation.pid,
                process_start_time=elicitation.process_start_time,
                pgid=elicitation.pgid,
            )
            interrupted_elicitation_id = elicitation.id
        _CP_PAUSE_PARK_AFTER_INTERRUPT.reached()  # worker signalled; the park is not yet durable
        self.ctx.stores.pause.record_pause_park(
            lease_id=lease.lease_id,
            chunk_id=lease.chunk_id,
            parked_at=now,
            interrupted_elicitation_id=interrupted_elicitation_id,
        )
        self.ctx.stores.resume_intent.record_resume_clear(lease_id=lease.lease_id, cleared_at=now)
        if self.ctx.events is not None:
            # Same "dormant" cause `park_on_ask` publishes (src/winter_fleet/runner/lifecycle/dormant.py) —
            # this write flips the same LeaseActivity.state to "parked", just via the operator-pause path.
            self.ctx.events.publish_lease_changed(
                lease.lease_id,
                lease.chunk_id,
                cause="dormant",
            )
        _log.info(
            "parked chunk on an operator pause — claim retained",
            chunk_id=lease.chunk_id,
            lease_id=lease.lease_id,
            epoch=lease.epoch,
            via=via,
        )

    def park_usage_limited(self) -> None:
        """Park a lease whose exited generation was classified usage-limited —
        the same durable park :meth:`park_paused` records, minus the kill: the worker has
        already exited by the time a usage limit is classified, so there is nothing live to
        tear down, and any in-flight elicitation record is the caller's own to clear (its
        own ``relaunch_count`` lives on that record, not here). The claim, route, epoch and
        session all survive; :class:`~winter_fleet.runner.lifecycle.dormant.DormantSession` resumes it
        once its floor opens on the mark the caller wrote ahead of this call."""
        lease = self.lease
        now = self.ctx.clock.now()
        self.ctx.stores.pause.record_pause_park(
            lease_id=lease.lease_id, chunk_id=lease.chunk_id, parked_at=now, cause=USAGE_LIMIT_PARK_CAUSE
        )
        self.ctx.stores.resume_intent.record_resume_clear(lease_id=lease.lease_id, cleared_at=now)
        if self.ctx.events is not None:
            # Same "dormant" cause `park_paused` publishes — this write flips the same
            # LeaseActivity.state to "parked", just via the usage-limit path.
            self.ctx.events.publish_lease_changed(lease.lease_id, lease.chunk_id, cause="dormant")
        _log.info(
            "parked chunk on a usage-limit pause — claim retained",
            chunk_id=lease.chunk_id,
            lease_id=lease.lease_id,
            epoch=lease.epoch,
        )

    def preempt(self, *, via: str) -> None:
        """Tear down an attempt an operator's restart superseded, and re-enter the node.

        Inverse of :meth:`abandon` in what survives — route, tenure and envs stay this runner's — and
        no retry is consumed. The fenced-out worker is killed and closed even under the local brake;
        only the re-entry spawn waits for it to lift."""
        lease = self.lease
        now = self.ctx.clock.now()
        if not cancel_shell(self.ctx, lease):
            return
        self._tear_down()  # best-effort hygiene; the epoch fence is the guarantee
        _CP_PREEMPT_AFTER_KILL.reached()  # recovery is the next tick's re-scan, off the still-higher fence
        park = self.ctx.stores.asks.open_park(lease.lease_id)
        if park is not None:
            self.ctx.stores.asks.record_park_resume(
                lease_id=lease.lease_id, question_id=park.question_id, resumed_at=now
            )
        self.close(LeaseClosureReason.PREEMPTED, now)
        self.ctx.stores.resume_intent.record_resume_clear(lease_id=lease.lease_id, cleared_at=now)
        _log.info("preempted by an operator restart", chunk_id=lease.chunk_id, lease_id=lease.lease_id, via=via)
        self.reenter()

    def reenter(self) -> None:
        """Spawn the chunk's re-aimed node into the environments this runner still holds (#370).

        Whether that spawn resumes anything is the envelope's to say, not this call's. The
        preempted attempt is already closed, so a hub failure here leaves the chunk held with no
        lease — the shape ADVANCE's held-chunk poll re-drives next tick."""
        lease = self.lease
        bindings = self.ctx.stores.environments.bindings_for_chunk(lease.chunk_id)
        if not bindings:
            _log.warning("restart with no bound env — cannot re-enter", chunk_id=lease.chunk_id)
            return
        if not Spawner(self.ctx).route_matches(lease.chunk_id, Environments(bindings).acquired):
            return
        try:
            with self.ctx.tracer.under(step_root(StepKey.attempt(lease.chunk_id, lease.epoch))):
                envelope = self.ctx.hub.get_envelope(lease.chunk_id)
        except (ChunkNotFoundError, ChunkEndedError):
            _log.warning("hub reports chunk unknown at restart — releasing envs", chunk_id=lease.chunk_id)
            self._release_environments()
            return
        except HubClientError:
            # The closure is durable and the worker already dead, so say so: ADVANCE's held-chunk
            # poll re-drives it next tick, but nothing else would surface the gap meanwhile.
            _log.warning("hub unreachable at restart re-entry — chunk held with no lease", chunk_id=lease.chunk_id)
            return
        _log.info("re-entering node on an operator restart", chunk_id=lease.chunk_id, node=envelope.node.node_name)
        Spawner(self.ctx).enter_node(lease.chunk_id, envelope, Environments(bindings).acquired, via="restart")

    def _release_environments(self, *, check_ownership: bool = False) -> bool:
        return release_held(
            self.lease.chunk_id,
            environments=self.ctx.stores.environments,
            workspaces=self.ctx.workspaces,
            audit=self.ctx.host_stores.runner_audit,
            identity=self.ctx.identity,
            release=self.ctx.env_release,
            may_release=self._unspawned_release_safe if check_ownership else None,
        )

    def _unspawned_release_safe(self, bindings: list[EnvBinding]) -> bool:
        """Recheck the hub after locking all local workspaces, before returning any environment."""
        runner_id = registered_runner_id(self.ctx.identity)
        if runner_id is None:
            return False
        try:
            view = self.ctx.hub.chunk_statuses([self.lease.chunk_id]).get(self.lease.chunk_id)
            if view is None:
                return self.ctx.hub.chunk_definitively_missing(self.lease.chunk_id)
        except HubClientError:
            return False
        return unspawned_release_safe(view, runner_id, bindings)

    def detached(self) -> bool:
        """True iff the hub no longer routes this chunk here, or it is gone outright.

        Unreachable hub → ``False``: a transport failure is never read as a detach. A 404 is the
        one exception — terminal, not something to wait out. Before the runner's first registration
        no route can be judged another's, so it answers ``False`` then too."""
        runner_id = registered_runner_id(self.ctx.identity)
        if runner_id is None:
            return False
        try:
            view = self.ctx.chunk_views.get(self.lease.chunk_id)
        except ChunkNotFoundError:
            return True  # the chunk no longer exists at the hub — terminal, not retryable
        except HubClientError:
            return False  # hub unreachable — last-known directive holds; keep working
        return routed_away(view, runner_id)

    def _braked(self) -> bool:
        """The runner's own brake holds back this attempt's escalations and starts."""
        if self.braked is not None:
            return self.braked
        return not Spawner(self.ctx).brakes().starts_processes

    def close(
        self,
        reason: LeaseChangeCause,
        at: datetime,
        event: dict[str, object] | None = None,
        *,
        closure_reason: str | None = None,
        escalation_cause: EscalationCause | None = None,
        escalation: Mapping[str, object] | None = None,
    ) -> None:
        """Close this lease. An ``event``, then an ``escalation`` payload, land in the outbound buffer
        in that order, in the same transaction as the closure they describe. Every closure path funnels
        through here — the one place to pump this lease's open transcript segment(s) before
        the closure's unit finalizes them. ``closure_reason`` overrides what is recorded, never the
        published cause; ``escalation_cause`` records why it escalated."""
        self._pump_lease_before_close()
        # Every open invocation boundary closes here too, BEFORE
        # `record_closure` — a crash between the two just retries this idempotent path.
        self.ctx.stores.invocation_boundaries.close_boundaries_for_lease(
            self.lease.lease_id, reason=closure_reason if closure_reason is not None else reason, at=at
        )
        facts: list[ClosureFact] = []
        if event:
            facts.append(ClosureFact(kind=EVENT_RECORDED, payload=json.dumps(event)))
        if escalation is not None:
            facts.append(ClosureFact(kind=ESCALATION_RECORDED, payload=json.dumps(escalation)))
        lease_id = self.lease.lease_id
        # The closure and the finalizing of its lease's open segments commit as one: segments are final by step
        # close, each final row on the transcript lane's own buffer.
        with self.ctx.stores.transactions.begin() as unit:
            transaction = unit.lock_set(leases=[lease_id])
            seqs = self.ctx.stores.lease_record.record_closure(
                lease_id=lease_id,
                chunk_id=self.lease.chunk_id,
                node_id=self.lease.node_id,
                reason=closure_reason if closure_reason is not None else reason,
                closed_at=at,
                facts=facts,
                escalation_cause=escalation_cause,
                transaction=transaction,
            )
            ledger = self.ctx.stores.transcript_ledger
            for segment in ledger.open_transcript_segments_for_lease(lease_id, transaction=transaction):
                ledger.finalize_transcript_segment(segment.segment_id, finalized_at=at, transaction=transaction)
        # After the closure commits, never before (decision: a crash between the two leaves at
        # most an orphan the startup sweep collects, never a still-active lease's directory gone).
        self.ctx.worker_scratch.remove(self.lease.lease_id)
        owners = self.ctx.harness_sets
        if owners is not None:
            owners.release_lease(self.lease.lease_id)
        if self.ctx.events is not None:
            # `reason` IS the LeaseChangeCause vocabulary — enforced by `close`'s and
            # `fail`'s own parameter type now, not by a comment's claim about callers.
            self.ctx.events.publish_lease_changed(
                lease_id,
                self.lease.chunk_id,
                cause=reason,
            )
            if reason == LeaseClosureReason.ESCALATED:
                # `open_escalations()`'s derivation — a closed-`escalated` lease not yet
                # superseded — begins reading open at exactly this instant.
                self.ctx.events.publish_escalation_changed(self.lease.chunk_id, cause="opened", lease_id=lease_id)
            for fact, seq in zip(facts, seqs, strict=True):
                # Each fact `record_closure` buffered alongside the closure — its own
                # fact-log row, distinct from the lease-changed frame above.
                self.ctx.events.publish_fact_changed(
                    seq=seq,
                    kind=fact.kind,
                    chunk_id=self.lease.chunk_id,
                    lease_id=lease_id,
                )

    def _kill_in_flight_elicitation(self) -> None:
        """Closing a lease kills its in-flight elicitation, if any — every
        closing path but park (fail, abandon, preempt) reaches here, so no path may leave a
        launched elicitation running against a lease nothing will ever collect. A pause park
        interrupts rather than kills, and leaves the elicitation standing for
        :class:`~winter_fleet.runner.lifecycle.dormant.DormantSession` to tear down on its own. Its
        output files are swept alongside the record — this is the one place every closing
        path already has the record, with its ``relaunch_count``, in hand."""
        lease = self.lease
        elicitation = self.ctx.stores.elicitations.in_flight_elicitation(lease.lease_id, lease.epoch)
        if elicitation is None:
            return
        # The shared, liveness-checked, pgid-preferring kill `_kill_process` above and
        # takeover's own elicitation teardown both reach through — never a bare pid signal.
        kill_owned_process(
            self.ctx.process,
            pid=elicitation.pid,
            process_start_time=elicitation.process_start_time,
            pgid=elicitation.pgid,
        )
        self.ctx.stores.elicitations.clear_elicitation(lease.lease_id, lease.epoch)
        self.ctx.elicitation_files.cleanup(lease.lease_id, lease.epoch, through_attempt=elicitation.relaunch_count)

    def _pump_lease_before_close(self) -> None:
        """The same best-effort promise :meth:`_kill_process` makes applies here too, weaker:
        exceptions never fail the closure, but delay is bounded, not eliminated — ``deadline`` is checked only BETWEEN
        ``_pump_one`` calls, so one in-flight read can run past ``PUMP_LEASE_MAX_SECONDS``,
        and it is minted fresh per call, so N closing leases pay it up to N times."""
        deadline = self.ctx.clock.now() + timedelta(seconds=PUMP_LEASE_MAX_SECONDS)
        try:
            TranscriptPump(self.ctx).pump_lease(self.lease.lease_id, deadline=deadline)
        except Exception:
            _log.exception(
                "transcript pump failed ahead of lease closure — closing anyway",
                lease_id=self.lease.lease_id,
                chunk_id=self.lease.chunk_id,
            )

    def _resolve_harness(self, session: SessionReference, *, via: str) -> IHarnessWorkerLifecycle | None:
        """Resolve ``session``'s recorded owner, logging and returning ``None`` — never
        raising — when it is unknown or unavailable."""
        try:
            harnesses = self.ctx.harnesses_for_lease(self.lease.lease_id)
            return harnesses.lifecycle(session.harness_id)
        except (UnknownHarnessError, UnavailableHarnessError) as exc:
            _log.error(
                "attempt step blocked by unavailable harness owner",
                via=via,
                chunk_id=self.lease.chunk_id,
                lease_id=self.lease.lease_id,
                harness_id=session.harness_id,
                detail=str(exc),
            )
            return None

    def _owner_block(self) -> tuple[SessionReference, UnknownHarnessError | UnavailableHarnessError] | None:
        """Whether :meth:`fail`'s own session — if any was ever recorded — has a recorded
        owner this runner cannot dispatch to right now, and the exception that
        says why. ``None`` both when no session exists yet (nothing recorded to check) and
        when the recorded owner resolves fine — the retry branch's own "nothing blocks a
        requeue" case."""
        session = self.lease.session
        if session is None:
            return None
        try:
            self.ctx.harnesses.lifecycle(session.harness_id)
        except (UnknownHarnessError, UnavailableHarnessError) as exc:
            return session, exc
        return None

    def _detail(self, reason: str, via: str, stderr_tail: str, note: str | None = None) -> dict[str, object]:
        """The ``(reason, via)`` that classified a :meth:`fail` branch, plus any captured
        stderr tail — every branch's ``detail``, whether it reaches the hub through
        :meth:`_event`'s payload or :class:`OutboundFacts.event`'s own."""
        detail: dict[str, object] = {"via": via, "reason": reason, "node": self.lease.node_name}
        if note:
            detail["note"] = note
        if stderr_tail:
            detail["stderr_tail"] = stderr_tail
        return detail

    def _event(
        self, kind: EventLogKind, message: str, reason: str, via: str, stderr_tail: str, note: str | None = None
    ) -> dict[str, object]:
        """The ``event.recorded`` payload one :meth:`fail` branch surfaces."""
        return event_payload(
            kind=kind,
            chunk_id=self.lease.chunk_id,
            lease_id=self.lease.lease_id,
            node_name=self.lease.node_name,
            message=message,
            detail=self._detail(reason, via, stderr_tail, note),
        )
