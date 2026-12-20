"""A chunk whose environments this runner holds, and the moves that keep it going."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.node_steps import ApplyOutcome
from winter_fleet.foundation.trace_ids import StepKey, step_root
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.runner.environments.repository import EnvBinding
from winter_fleet.runner.hub.client import ChunkEndedError, ChunkNotFoundError, HubClientError
from winter_fleet.runner.lifecycle.binding_recovery import BindingRecoverySweep, RecoveryContext
from winter_fleet.runner.lifecycle.guarded_env_release import release_held
from winter_fleet.runner.lifecycle.model import (
    ApplyMove,
    HeldChunkMove,
    TakeoverHolds,
    apply_move,
    gate_resolution_epoch,
    gate_resolution_lease_id,
    held_chunk_move,
    held_chunk_reads_local_epoch,
    spawn_hold,
)
from winter_fleet.runner.lifecycle.registration import registered_runner_id
from winter_fleet.runner.lifecycle.spawn import Environments, Spawner, SuppressionCause
from winter_fleet.runner.node_steps.chunk_state import ChunkGate, ChunkState
from winter_fleet.runner.node_steps.envelope import Envelope
from winter_fleet.runner.node_steps.submissions import Completion
from winter_fleet.runner.throttle.gate import StartKind
from winter_fleet.runner.throttle.release import (
    ReleaseContext,
    releases_between_steps,
    releases_on_decline,
)

_log = get_logger("winter_fleet.runner.loop")


class HeldChunkContext(RecoveryContext, ReleaseContext, Protocol): ...


def _release(ctx: HeldChunkContext, chunk_id: str) -> bool:
    return release_held(
        chunk_id,
        environments=ctx.stores.environments,
        workspaces=ctx.workspaces,
        audit=ctx.host_stores.runner_audit,
        identity=ctx.identity,
        release=ctx.env_release,
    )


def offer_between_steps(ctx: HeldChunkContext, envelope: Envelope, *, epoch: int, via: str) -> bool:
    """Hold back a declined agent step while offering its route. Neither side of a shell handoff can be released."""
    if envelope.node.mode == "shell" or not releases_on_decline(ctx.config.throttle):
        return False
    chunk_id = envelope.chunk_id
    latest = ctx.stores.lease_record.latest_lease_for_chunk(chunk_id)
    if latest is not None and ctx.stores.lease_record.shell_phase(latest.lease_id) is not None:
        # A fresh claim cannot restore worktree edits carried through this shell visit.
        return False
    suppression = Spawner(ctx).suppression(start=StartKind.STEP, via=via, chunk_id=chunk_id)
    declined = suppression is not None and suppression.cause is SuppressionCause.DECLINED
    if not releases_between_steps(ctx.config.throttle, declined=declined):
        return False

    try:
        view = ctx.chunk_views.get(chunk_id)
    except HubClientError:
        return True
    if (view.latest_epoch or 0) == epoch:
        BindingRecoverySweep(ctx).begin_release(chunk_id, view, kind="throttled")
    return True


@dataclass(frozen=True)
class HeldChunk:
    """A chunk this runner holds environments for, driven one move at a time — by the hub's
    answer to an applied step, or by polling when no lease is active."""

    ctx: HeldChunkContext
    chunk_id: str

    def apply(
        self, outcome: ApplyOutcome | Unrecognized, next_envelope: Envelope | None, bindings: list[EnvBinding]
    ) -> None:
        # Only a next node can be spawned into a pause, so only then is the chunk's pause read.
        view = self._chunk_view() if next_envelope is not None else None
        hold = spawn_hold(view) if view is not None else None
        move = apply_move(outcome, next_envelope, hold=hold)
        if move is ApplyMove.ENTER_NEXT and next_envelope is not None:
            if not Spawner(self.ctx).route_matches(self.chunk_id, Environments(bindings).acquired):
                return
            Spawner(self.ctx).enter_node(
                self.chunk_id, next_envelope, Environments(bindings).acquired, via="apply-response"
            )
        elif move is ApplyMove.HOLD_PAUSED:
            # The binding is held; the node entry after the pause lifts is `adopt_enters_node`'s.
            _log.info("next node waits out the chunk's pause — holding envs", chunk_id=self.chunk_id)
        elif move is ApplyMove.HOLD_STATUS_UNRECOGNIZED and view is not None:
            _log.warning(
                "next node waits — chunk status not recognized, holding envs",
                chunk_id=self.chunk_id,
                status=str(view.status),
            )
        elif move is ApplyMove.HOLD_FOR_HUB_NODE:
            _log.info("hub node took over — holding envs until terminal", chunk_id=self.chunk_id)
        elif move is ApplyMove.RELEASE_MIGRATED:
            # A cross-graph migration already released the route — tear the attempt down;
            # the chunk is claimed afresh under the new graph rather than continued in place.
            _log.info("chunk migrated to another graph — releasing envs", chunk_id=self.chunk_id)
            _release(self.ctx, self.chunk_id)
        elif move is ApplyMove.RELEASE_DONE:
            _release(self.ctx, self.chunk_id)
        elif move is ApplyMove.HOLD_AT_GATE:
            _log.info("chunk parked at human gate", chunk_id=self.chunk_id)  # waiting_on_human
        elif isinstance(outcome, Unrecognized):
            _log.warning(
                "apply outcome not recognized — holding envs for the hub's chunk status",
                chunk_id=self.chunk_id,
                outcome=outcome.raw,
            )

    def drive(self, takeovers: TakeoverHolds | None = None) -> None:
        """Drive a chunk the runner holds with no active lease (:func:`held_chunk_move`)."""
        try:
            view = self.ctx.chunk_views.get(self.chunk_id)
        except ChunkNotFoundError:
            _log.warning("hub reports held chunk unknown — releasing envs", chunk_id=self.chunk_id)
            _release(self.ctx, self.chunk_id)
            return
        except HubClientError:
            return
        takeovers = takeovers if takeovers is not None else TakeoverHolds()
        # The local epoch is read only where a decision compares against it (`bzh:bulk-reconstitution`).
        reads_epoch = held_chunk_reads_local_epoch(view) or takeovers.covers(self.chunk_id)
        local_epoch = self.ctx.stores.lease_record.latest_epoch(self.chunk_id) if reads_epoch else 0
        runner_id = registered_runner_id(self.ctx.identity)
        if runner_id is None:
            return  # whether the route is still ours waits for the runner's first registration
        entering = (
            view.status == ChunkStatus.RUNNING and view.latest_epoch is not None and view.latest_epoch > local_epoch
        )
        bindings = self.ctx.stores.environments.bindings_for_chunk(self.chunk_id) if entering else []
        bound_at = min((binding.bound_at for binding in bindings), default=None)
        move = held_chunk_move(
            view,
            runner_id=runner_id,
            local_latest_epoch=local_epoch,
            lease_in_binding_tenure=(
                self.ctx.stores.lease_record.has_lease_in_binding_tenure(self.chunk_id, bound_at)
                if bound_at is not None
                else False
            ),
            taken_over=takeovers.holds(self.chunk_id, local_epoch),
        )
        if move is HeldChunkMove.RELEASE_DONE:
            _log.info("delivery landed — releasing envs", chunk_id=self.chunk_id)
            _release(self.ctx, self.chunk_id)
        elif move is HeldChunkMove.RELEASE_STOPPED:
            _log.info("held chunk stopped — releasing envs", chunk_id=self.chunk_id)
            _release(self.ctx, self.chunk_id)
        elif move is HeldChunkMove.RELEASE_DETACHED_GATE:
            _log.info("gate-parked chunk no longer routed here — releasing envs", chunk_id=self.chunk_id)
            _release(self.ctx, self.chunk_id)
        elif move is HeldChunkMove.RESOLVE_GATE and view.decision is not None:
            self._resolve_gate(view.decision, view.latest_epoch)
        elif move is HeldChunkMove.SPAWN_ADVANCED and view.latest_epoch is not None:
            if not Spawner(self.ctx).route_matches(self.chunk_id, Environments(bindings).acquired):
                return
            self._spawn_advanced_node(view.latest_epoch)
        elif move is HeldChunkMove.POLL_HUB_NODE:
            # A chunk parked at a hub node — drive it one step; a no-op leaves this binding
            # held and polled again next tick.
            self._poll_hub_node(view.latest_epoch)
        # Every other shape keeps its binding and is polled again next tick.

    def _chunk_view(self) -> ChunkState | None:
        """The chunk's hub view, or ``None`` when unreadable — read as nothing holding the next node."""
        try:
            return self.ctx.chunk_views.get(self.chunk_id)
        except HubClientError:
            return None

    def _poll_hub_node(self, latest_epoch: int | None) -> None:
        """Wake the hub's flow driver for a chunk parked at a hub node via ``POST /chunks/{id}/hub-advance``.
        The flow driver drives the hub node on its own; the call only prompts its next turn. A no-op or
        transport failure is swallowed."""
        try:
            with self.ctx.tracer.under(step_root(StepKey.attempt(self.chunk_id, (latest_epoch or 0) + 1))):
                self.ctx.hub.hub_advance(self.chunk_id)
        except HubClientError:
            return  # hub unreachable — retried next tick
        self.ctx.chunk_views.invalidate(self.chunk_id)  # a later get() this tick sees the step

    def _spawn_advanced_node(self, latest_epoch: int) -> None:
        """Spawn the held chunk's current node into its already-bound, warm environment.

        The chunk advanced while this runner retained the route, so no active lease was minted
        for it and nothing else will spawn it (#63)."""
        bindings = self.ctx.stores.environments.bindings_for_chunk(self.chunk_id)
        if not bindings:
            _log.warning("held chunk advanced with no bound env — cannot spawn", chunk_id=self.chunk_id)
            return
        try:
            with self.ctx.tracer.under(step_root(StepKey.attempt(self.chunk_id, latest_epoch))):
                envelope = self.ctx.hub.get_envelope(self.chunk_id)
        except (ChunkNotFoundError, ChunkEndedError):
            _log.warning("hub reports advanced chunk unknown — releasing envs", chunk_id=self.chunk_id)
            _release(self.ctx, self.chunk_id)
            return
        except HubClientError:
            return  # hub unreachable — the transition is durable at the hub; retry next tick
        if offer_between_steps(self.ctx, envelope, epoch=latest_epoch, via="advance"):
            return
        _log.info("hub advanced held chunk into a fresh node — spawning", chunk_id=self.chunk_id)
        Spawner(self.ctx).enter_node(self.chunk_id, envelope, Environments(bindings).acquired, via="advance")

    def _resolve_gate(self, decision: ChunkGate, hub_epoch: int | None) -> None:
        """Record the resolving transition for a decided gate and continue in place.

        Submits at the chunk's current epoch — the parked step's, or a later one when a claim was
        reserved after a route-releasing landing — and references the decision id, which is what
        makes a transition out of a human-judged node legal."""
        parked = self.ctx.stores.lease_record.latest_lease_for_chunk(self.chunk_id)
        epoch = gate_resolution_epoch(hub_epoch, decision)
        submission = Completion(
            choice=decision.resolved_choice or "",
            epoch=epoch,
            from_node_id=decision.node_id,
            artifacts=[],  # the decision's artifacts already landed
            decision_id=decision.decision_id,
            # Not buffered, so stamped directly at submit.
            route_token=self.ctx.stores.tokens.route_token(self.chunk_id),
            lease_id=gate_resolution_lease_id(parked, epoch),
        )
        try:
            gate = StepKey.gate(self.chunk_id, epoch, decision.decision_id)
            with self.ctx.tracer.under(step_root(gate)):
                response = self.ctx.hub.submit_completion(self.chunk_id, submission)
        except HubClientError:
            return  # the resolution is durable at the hub; retry next tick
        if response.outcome == ApplyOutcome.FAILURE:
            _log.warning("resolving transition rejected", chunk_id=self.chunk_id, detail=response.detail or "")
            return
        self.ctx.chunk_views.invalidate(self.chunk_id)  # a later get() this tick sees the resolution
        _log.info("gate resolved — advancing chunk", chunk_id=self.chunk_id, choice=decision.resolved_choice)
        self.apply(
            response.outcome, response.next_envelope, self.ctx.stores.environments.bindings_for_chunk(self.chunk_id)
        )
