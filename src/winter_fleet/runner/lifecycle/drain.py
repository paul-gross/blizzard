"""Draining the outbound buffer: contiguous runs of generic-kind facts batched into one
``push_facts`` call each, completions and decisions still delivered one at a time — in
order except for paused shell submissions, until a delivery fails."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

from winter_fleet.foundation.crash import crashpoint
from winter_fleet.foundation.escalation_causes import EscalationCause
from winter_fleet.foundation.fact_kinds import LEASE_MINTED
from winter_fleet.foundation.leases import LeaseClosureReason
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.node_steps import ApplyOutcome
from winter_fleet.foundation.roles import collaborator
from winter_fleet.foundation.trace_ids import StepKey, step_root
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.runner.hub.client import CompletionRefused, HubClientError, PushedFact
from winter_fleet.runner.hub.outbound import buffered_completion, buffered_gate
from winter_fleet.runner.hub.outbound_buffer import BufferedFact
from winter_fleet.runner.leases.model import Lease
from winter_fleet.runner.lifecycle import shell_crash
from winter_fleet.runner.lifecycle.attempt import Attempt
from winter_fleet.runner.lifecycle.held_chunk import HeldChunk, HeldChunkContext
from winter_fleet.runner.lifecycle.model import (
    COMPLETION_CLOSURES,
    CompletionMove,
    DecisionMove,
    chunk_paused,
    completion_move,
    decision_move,
    spend_cap_detail,
    spend_cap_reached,
)
from winter_fleet.runner.lifecycle.registration import registered_runner_id
from winter_fleet.runner.lifecycle.spawn import SpawnConfig
from winter_fleet.runner.node_steps.chunk_state import ChunkSpend
from winter_fleet.runner.node_steps.submissions import ApplyReply

_log = get_logger("winter_fleet.runner.loop")

#: This drain's own per-``run()`` slice bound — a large backlog drains over
#: several ticks rather than one run holding the whole buffer's payload set in memory.
DRAIN_LIMIT = 100

# Submit -> ack -> apply-response. The after-submit.before-ack window is the lost-ack replay
# the hub's idempotency must absorb.
_CP_BEFORE_SUBMIT = crashpoint("flush.before-submit", "completion at head of buffer; not submitted")
_CP_AFTER_SUBMIT = crashpoint("flush.after-submit.before-ack", "hub applied the completion; ack not recorded")
_CP_AFTER_ACK = crashpoint("flush.after-ack.before-apply-response", "ack recorded; apply-response not consumed")
_CP_AFTER_APPLY = crashpoint("flush.after-apply-response", "apply-response consumed; chunk continued in place")

# The between-attempts boundary the per-chunk spend cap checks at: a crash here leaves no
# active lease. On the ordinary close-and-apply path there is no escalation, and FILL's
# interrupted-claim reconcile recovers it; on the spend-cap path the escalating close has
# already committed its `escalation.recorded` fact beside the closure, so nothing is owed.
_CP_AFTER_CLOSURE = crashpoint(
    "advance.after-closure.before-cost-cap-check", "attempt closed; cap check and next-step decision not yet made"
)


class DrainConfig(SpawnConfig, Protocol):
    @property
    def chunk_cap_usd(self) -> float | None: ...


@collaborator
@dataclass
class DrainCursor:
    """Only paused submissions can remain behind this cursor. A restart safely scans from zero."""

    after: int = 0
    horizon: int = 0

    def advance(self, through: int, *, horizon: int) -> None:
        # Freeze the end on the first full page: continuous arrivals must not starve a resumed head.
        if through >= horizon:
            self.after = self.horizon = 0
        else:
            self.horizon = horizon
            self.after = through


class DrainContext(HeldChunkContext, Protocol):
    @property
    def drain_cursor(self) -> DrainCursor: ...

    @property
    def config(self) -> DrainConfig: ...


@dataclass(frozen=True)
class OutboundDrain:
    """The single flusher for this runner's store-and-forward buffer."""

    ctx: DrainContext

    def run(self) -> None:
        # An uncaught raise would escape through `Pull` and skip Fill and Advance.
        try:
            self._run_unsafe()
        except Exception:
            _log.exception("outbound drain failed — continuing the tick", runner_name=self.ctx.config.runner_name)

    def _paused_shell_chunks(self, chunks: dict[int, str]) -> set[str]:
        if not chunks:
            return set()
        runner = registered_runner_id(self.ctx.identity)
        if runner is None:
            return set()
        try:
            views = self.ctx.chunk_views.get_many(chunks.values())
        except HubClientError:
            return set()  # no confirmed pause: retain normal FIFO delivery and replay
        return {chunk for chunk, view in views.items() if view.route_runner_id == runner and chunk_paused(view)}

    def _run_unsafe(self) -> None:
        """Walk this tick's own bounded slice in seq order, batching every contiguous
        run of generic-kind facts into one ``push_facts`` call; a completion or decision
        fact first flushes the run collected so far, then routes to its own arm unchanged."""
        cursor = self.ctx.drain_cursor
        outbound = self.ctx.stores.outbound
        chunks = outbound.pending_shell_chunks(after=cursor.after, limit=DRAIN_LIMIT)
        through = max(chunks) if len(chunks) == DRAIN_LIMIT else None
        paused = self._paused_shell_chunks(chunks)
        facts = outbound.pending_outbound(
            limit=DRAIN_LIMIT, after=cursor.after, through=through, defer_submissions=paused
        )
        if not self._deliver(facts, paused):
            return
        if through is not None or cursor.after:
            horizon = cursor.horizon or outbound.recent_outbound(1)[0].seq
            # A full payload page may end before the discovery page, with unpushed events between them.
            last = facts[-1].seq if len(facts) == DRAIN_LIMIT else through or horizon
            cursor.advance(last, horizon=horizon)

    def _deliver(self, facts: list[BufferedFact], paused: set[str]) -> bool:
        run: list[BufferedFact] = []
        shells = self.ctx.stores.lease_record.shell_phases(
            [fact.lease_id for fact in facts if fact.lease_id and (fact.kind == LEASE_MINTED or fact.is_completion)]
        )
        for fact in facts:
            # Only submissions bypass /events: skipping a generic seq would lose it below the hub's high-water.
            if fact.is_submission and fact.chunk_id in paused:
                continue
            shell = fact.lease_id in shells
            mint = shell and fact.kind == LEASE_MINTED
            if not fact.is_submission and not mint:
                run.append(fact)
                continue
            if run:
                if not self._flush_run(run):
                    return False  # transport failure — retry from the same cursor
                run = []
            if mint:
                delivered = self._flush_run([fact], shell_mint=True)
            elif fact.is_completion:
                result = self._completion(fact, shell=shell)
                if result == "paused" and fact.chunk_id is not None:
                    paused.add(fact.chunk_id)
                    continue
                delivered = result is True
            else:
                delivered = self._decision(fact)
            if not delivered:
                return False
        return not run or self._flush_run(run)

    def _flush_run(self, run: list[BufferedFact], *, shell_mint: bool = False) -> bool:
        """Push one contiguous run of generic-kind facts to POST /events in a single
        request, then ack every seq the run carried."""
        pushed = [PushedFact(seq=fact.seq, kind=fact.kind, payload_text=fact.payload) for fact in run]
        try:
            ack = self.ctx.hub.push_facts(pushed)
        except HubClientError:
            return False  # hub unreachable — the whole run stays buffered, retried next tick
        # Every chunk this run named a fact for, so a later get() this tick sees the push.
        for chunk_id in {fact.chunk_id for fact in run if fact.chunk_id}:
            self.ctx.chunk_views.invalidate(chunk_id)
        if shell_mint:
            fact = run[0]
            assert fact.lease_id is not None
            shell_crash.MINT_RESPONSE.reached()
            if fact.seq in ack.rejected:
                disposition = "route_ended" if fact.seq in ack.route_ended else "denied"
            elif fact.seq in ack.applied or fact.seq in ack.already_applied:
                disposition = "admitted"
            else:
                return False  # an incomplete reply does not authorize this or any later sequence
            acked_at = self.ctx.clock.now()
            with self.ctx.stores.transactions.begin() as unit:
                locked = unit.lock_set(leases=[fact.lease_id])
                if self.ctx.stores.outbound.ack_shell_mint(
                    fact.seq, fact.lease_id, acked_at=acked_at, transaction=locked
                ):
                    self.ctx.stores.lease_record.record_shell_disposition(
                        fact.lease_id, disposition=disposition, at=acked_at, transaction=locked
                    )
            self._publish_ack(fact)
            return True
        for fact in run:
            if fact.seq in ack.rejected:
                # A contract rejection is not idempotency — surface it, but do not wedge the
                # FIFO drain on a fact the hub will never accept: ack and move on.
                if fact.seq in ack.route_ended:
                    _log.warning(
                        "hub rejected buffered fact",
                        reason="chunk route ended",
                        seq=fact.seq,
                        kind=fact.kind,
                        chunk_id=fact.chunk_id,
                    )
                else:
                    _log.error("hub rejected buffered fact", seq=fact.seq, kind=fact.kind)
        self._ack_run(run)
        return True

    def _completion(self, fact: BufferedFact, *, shell: bool = False) -> bool | Literal["paused"]:
        """Submit a buffered completion and drive its apply-response.

        Idempotent by construction: the apply is epoch-idempotent, and the response is acted on
        only while the lease is still active, so a re-flush past a lost ack just clears the
        buffer."""
        if shell and self.ctx.stores.lease_record.active_lease(fact.lease_id or "") is None:
            self._ack(fact)
            return True
        submission = buffered_completion(fact)
        _CP_BEFORE_SUBMIT.reached()
        try:
            with self.ctx.tracer.under(step_root(StepKey.attempt(fact.chunk_id or "", submission.epoch))):
                response = self.ctx.hub.submit_completion(fact.chunk_id or "", submission)
        except CompletionRefused as exc:
            if not shell:
                return False  # agent submissions retain their existing replay semantics
            # As for an apply failure, only a fresh ownership read can authorize a retry.
            response = ApplyReply(ApplyOutcome.FAILURE, detail=str(exc))
        except HubClientError:
            return False  # stays durable in the buffer; the mid-node worker is unaffected
        _CP_AFTER_SUBMIT.reached()  # hub applied it; a crash here is the lost-ack replay
        if fact.chunk_id:
            self.ctx.chunk_views.invalidate(fact.chunk_id)  # a later get() this tick sees the apply
        if shell:
            shell_crash.REMOTE_APPLY.reached()
            lease = self.ctx.stores.lease_record.active_lease(fact.lease_id or "")
            if lease is not None:
                if response.outcome == ApplyOutcome.FAILURE:
                    if Attempt(self.ctx, lease).reject_shell(via="shell-completion") == "paused":
                        return "paused"  # pause raced the slice read; keep the original seq pending
                else:
                    self._consume(lease, response)
                if self.ctx.stores.lease_record.active_lease(lease.lease_id) is not None:
                    return False  # ownership unreadable, or a deferred disposition
            shell_crash.DISPOSITION.reached()
            self._ack(fact)
            return True
        self._ack(fact)
        _CP_AFTER_ACK.reached()
        lease = self.ctx.stores.lease_record.active_lease(fact.lease_id or "")
        if lease is None:
            return True  # already advanced on an earlier flush whose ack was lost
        self._consume(lease, response)
        _CP_AFTER_APPLY.reached()
        return True

    def _decision(self, fact: BufferedFact) -> bool:
        """Submit a buffered runner-config gate decision and park the chunk.

        There is no next envelope to continue into, so the flush closes the lease and holds the
        environments. The apply is natural-key idempotent, so a re-flush just clears the buffer."""
        submission = buffered_gate(fact)
        try:
            with self.ctx.tracer.under(step_root(StepKey.attempt(fact.chunk_id or "", submission.epoch))):
                response = self.ctx.hub.submit_decision(fact.chunk_id or "", submission)
        except HubClientError:
            return False  # decision stays durable in the buffer; retried next tick
        if fact.chunk_id:
            self.ctx.chunk_views.invalidate(fact.chunk_id)  # a later get() this tick sees the apply
        self._ack(fact)
        lease = self.ctx.stores.lease_record.active_lease(fact.lease_id or "")
        if lease is None:
            return True  # already parked on an earlier flush whose ack was lost
        if decision_move(response.outcome) is DecisionMove.FAIL:
            _log.warning("decision rejected on flush", chunk_id=lease.chunk_id, detail=response.detail or "")
            Attempt(self.ctx, lease).fail(reason=LeaseClosureReason.FAILED, via="pull")
            return True
        if isinstance(response.outcome, Unrecognized):
            _log.warning(
                "decision outcome not recognized — parking", chunk_id=lease.chunk_id, outcome=response.outcome.raw
            )
        Attempt(self.ctx, lease).close(LeaseClosureReason.PARKED, self.ctx.clock.now())
        _log.info("chunk parked at runner-config gate", chunk_id=lease.chunk_id, node=lease.node_name)
        return True

    def _consume(self, lease: Lease, response: ApplyReply) -> None:
        """Record the closure and continue in place per the hub's apply-response.

        Between the closure and any next-attempt spawn sits the boundary the per-chunk spend cap
        checks at: the attempt just closed is genuinely done, so parking here kills nothing live."""
        may_advance = response.outcome == ApplyOutcome.NEXT or isinstance(response.outcome, Unrecognized)
        breach = self._spend_cap_breach(lease) if may_advance else None
        move = completion_move(response.outcome, capped=breach is not None)
        if move is CompletionMove.FAIL:
            _log.warning("completion rejected on flush", chunk_id=lease.chunk_id, detail=response.detail or "")
            Attempt(self.ctx, lease).fail(reason=LeaseClosureReason.FAILED, via="pull")
            return
        if move is CompletionMove.ESCALATE_SPEND_CAP and breach is not None:
            cost, cap = breach
            Attempt(self.ctx, lease).close_escalated(
                self.ctx.clock.now(), cause=EscalationCause.SPEND_CAP, detail=spend_cap_detail(cost, cap)
            )
            _CP_AFTER_CLOSURE.reached()
            return
        Attempt(self.ctx, lease).close(COMPLETION_CLOSURES[CompletionMove.CLOSE_AND_APPLY].reason, self.ctx.clock.now())
        _CP_AFTER_CLOSURE.reached()
        HeldChunk(self.ctx, lease.chunk_id).apply(
            response.outcome, response.next_envelope, self.ctx.stores.environments.bindings_for_chunk(lease.chunk_id)
        )

    def _spend_cap_breach(self, lease: Lease) -> tuple[ChunkSpend, float] | None:
        """The chunk's spend and the cap it reached, when it has (:func:`spend_cap_reached`).

        Reads the hub-derived total (``bzh:facts-not-status``), never a local sum."""
        cap = self.ctx.config.chunk_cap_usd
        if cap is None:
            return None
        try:
            view = self.ctx.chunk_views.get(lease.chunk_id)
        except HubClientError:
            # Covers ChunkNotFoundError too — re-checked at the next step boundary either way.
            return None
        cost = view.cost
        if not spend_cap_reached(cost, cap):
            return None
        _log.warning(
            "chunk parked — spend cap exceeded",
            chunk_id=lease.chunk_id,
            cap_usd=cap,
            spend_usd=cost.figure.amount(),
            cost_partial=cost.cost_partial,
            estimated_cost_usd=cost.estimated_cost_usd,
        )
        return cost, cap

    def _ack(self, fact: BufferedFact) -> None:
        self.ctx.stores.outbound.ack_outbound(fact.seq, acked_at=self.ctx.clock.now())
        self._publish_ack(fact)

    def _publish_ack(self, fact: BufferedFact) -> None:
        if self.ctx.events is not None:
            # Re-announces the enqueue's own seq — the fact log's `acked_at` marker
            # otherwise stays stale until the next backstop poll; the published event carries no acked state.
            self.ctx.events.publish_fact_changed(
                seq=fact.seq,
                kind=fact.kind,
                chunk_id=fact.chunk_id,
                lease_id=fact.lease_id,
            )

    def _ack_run(self, run: list[BufferedFact]) -> None:
        """One store transaction acks every seq the delivered run carried."""
        acked_at = self.ctx.clock.now()
        self.ctx.stores.outbound.ack_outbound_batch([fact.seq for fact in run], acked_at=acked_at)
        if self.ctx.events is not None:
            for fact in run:
                self.ctx.events.publish_fact_changed(
                    seq=fact.seq,
                    kind=fact.kind,
                    chunk_id=fact.chunk_id,
                    lease_id=fact.lease_id,
                )
