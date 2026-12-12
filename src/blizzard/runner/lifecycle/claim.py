"""Claiming a chunk's route — off the ready queue, and again after an interrupted claim."""

from __future__ import annotations

from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from typing import Protocol

from blizzard.foundation.chunk_status import ChunkStatus
from blizzard.foundation.crash import crashpoint
from blizzard.foundation.leases import LeaseClosureReason
from blizzard.foundation.logging import get_logger
from blizzard.foundation.queue_policy import QueueMatchPolicy
from blizzard.foundation.trace_ids import StepKey, step_root
from blizzard.runner.environments.provider import (
    AcquiredEnvironment,
    EnvironmentPreparationError,
    WorkspaceAcquisitionError,
    WorktreeTarget,
)
from blizzard.runner.environments.recovery import IWriteBindingRecoveryRepository, pending_recovery_chunks
from blizzard.runner.environments.repository import (
    EnvBinding,
    EnvironmentHeldError,
    HostEnvBinding,
    IWriteEnvironmentRepository,
    group_bindings_by_chunk,
    releasable_after_refusal,
    require_unheld,
)
from blizzard.runner.environments.workspaces import IWorkspaceAcquisition
from blizzard.runner.harness.capability_snapshot import HarnessCapability
from blizzard.runner.hub.client import ChunkEndedError, ChunkNotFoundError, ClaimRequest, HubClientError, QueueEntry
from blizzard.runner.hub.outbound import OutboundFacts
from blizzard.runner.leases.escalations import ParkedEscalation
from blizzard.runner.leases.operator_requests import IReadRequeueRepository
from blizzard.runner.lifecycle.attempt import Attempt
from blizzard.runner.lifecycle.binding_recovery import BindingRecoverySweep, RecoveryContext, RecoveryStores
from blizzard.runner.lifecycle.guarded_env_release import release_held
from blizzard.runner.lifecycle.held_chunk import offer_between_steps
from blizzard.runner.lifecycle.model import (
    ClaimVerdict,
    InterruptedClaimMove,
    adopt_enters_node,
    claim_carries_decision,
    claim_denial_fields,
    claim_disposition,
    claim_verdict,
    interrupted_claim_move,
    owns_node_entry,
    pick_claim_entry,
    reclaim_verdict,
    recovery_owner,
)
from blizzard.runner.lifecycle.registration import registered_runner_id, shell_capable
from blizzard.runner.lifecycle.routing import RoutedBinding
from blizzard.runner.lifecycle.spawn import (
    Environments,
    SpawnConfig,
    Spawner,
    SpawnHostStores,
)
from blizzard.runner.lifecycle.takeover import IWriteTakeoverRepository, OpenTakeover
from blizzard.runner.node_steps.chunk_state import ChunkState
from blizzard.runner.node_steps.envelope import Envelope
from blizzard.runner.throttle.release import ReleaseContext

_log = get_logger("blizzard.runner.loop")

# Bind before claiming so the next tick can reconcile a crash in that window.
_CP_BEFORE_ACQUIRE = crashpoint("fill.before-env-acquire", "peeked a ready chunk; envs not acquired")
_CP_AFTER_ACQUIRE = crashpoint("fill.after-env-acquire.before-bind", "envs acquired; binding not recorded")
_CP_AFTER_BIND = crashpoint("fill.after-bind.before-claim", "binding recorded; route not claimed at the hub")
_CP_AFTER_CLAIM = crashpoint("fill.after-claim.before-spawn", "hub holds the route; lease not minted")

#: What each lost claim logs before its binding is released.
_CLAIM_LOSS_LOG: dict[ClaimVerdict, str] = {
    ClaimVerdict.PAUSED: "route claim denied — the hub refused this runner",
    ClaimVerdict.NOT_CLAIMABLE: "route claim denied — chunk not claimable",
    ClaimVerdict.DEPENDENCY: "route claim denied — unmet prerequisite",
    ClaimVerdict.INCOMPATIBLE: "route claim denied — runner incompatible with chunk",
    ClaimVerdict.LOST: "route claim lost the race",
}


class ClaimStores(RecoveryStores, Protocol):
    @property
    def binding_recovery(self) -> IWriteBindingRecoveryRepository: ...
    @property
    def environments(self) -> IWriteEnvironmentRepository: ...
    @property
    def requeue(self) -> IReadRequeueRepository: ...
    @property
    def takeover(self) -> IWriteTakeoverRepository: ...


class IPoolHeldRead(Protocol):
    """What a workspace's shared pool holds, across every runner of the host."""

    def held_workspace_bindings(self, workspace_id: str) -> list[EnvBinding]: ...
    def held_workspace_bindings_with_runner(self, workspace_id: str) -> list[HostEnvBinding]: ...


class ClaimHostStores(SpawnHostStores, Protocol):
    @property
    def runner_audit(self) -> IPoolHeldRead: ...


class ClaimConfig(SpawnConfig, Protocol):
    @property
    def queue_strict(self) -> bool: ...
    @property
    def bound_workspace_ids(self) -> tuple[str, ...]: ...


class ClaimContext(RecoveryContext, ReleaseContext, Protocol):
    @property
    def stores(self) -> ClaimStores: ...
    @property
    def host_stores(self) -> ClaimHostStores: ...
    @property
    def config(self) -> ClaimConfig: ...
    @property
    def workspaces(self) -> IWorkspaceAcquisition: ...
    def capability_snapshot(self) -> tuple[HarnessCapability, ...]: ...


def _defers_to_open_decision(ctx: ClaimContext, chunk_id: str, envelope: Envelope) -> bool:
    """Whether a won claim leaves its node unentered: the chunk's node visit already holds a gate decision, which
    the held-chunk drive holds or resolves this tick, or the chunk's view is unreadable, which the next tick's
    interrupted-claim reconcile decides. The binding and the stored route token stay either way."""
    try:
        view = ctx.chunk_views.get(chunk_id)
    except HubClientError:
        _log.info("won claim not entered — chunk view unreadable; reconciled next tick", chunk_id=chunk_id)
        return True
    if claim_carries_decision(view, envelope.node.node_id):
        _log.info(
            "won claim not entered — the node visit already holds a gate decision",
            chunk_id=chunk_id,
            decision_id=view.decision.decision_id if view.decision is not None else None,
        )
        return True
    return False


def _honors_targets(ctx: ClaimContext, bindings: tuple[RoutedBinding, ...]) -> bool:
    """Whether every workspace the routed bindings claim into prepares repositories at the targets a peek names — what
    the peek tells the hub, which otherwise offers no chunk a project link's own branch targets."""
    providers = [ctx.workspaces.provider(binding.workspace_id) for binding in bindings]
    return all(provider is not None and provider.honors_targets() for provider in providers)


def _prepared_targets(ctx: ClaimContext, chunk_id: str) -> tuple[WorktreeTarget, ...] | None:
    """The targets the chunk's held binding was prepared at, read from the binding rather than a fresh peek, for the
    claim to name; ``None`` when it was prepared at none."""
    return ctx.stores.environments.held_targets(chunk_id) or None


@dataclass
class ReadyQueue:
    """The hub's ready queue as the runner's routed bindings see it — one peek naming their projects, then for the
    returned entry: acquire its environments all-or-nothing from its project's workspace, bind them locally, then race
    for the route. ``_entries`` is one peek's own snapshot, holding at most one entry when a capability-asserting
    runner peeks fresh before every ``claim_one()`` (``tests/unit/runner/loop/test_loop.py``'s pinning)."""

    ctx: ClaimContext
    bindings: tuple[RoutedBinding, ...]
    _entries: list[QueueEntry] = field(default_factory=list[QueueEntry])
    #: The workspace the last ``claim_one()`` found out of environments, so the caller stops peeking for its projects.
    env_bound_workspace_id: str | None = None
    #: A multi-environment request can fail while the pool still serves another project.
    env_bound_project_id: str | None = None
    _binding: RoutedBinding | None = None

    @classmethod
    def peeked(cls, ctx: ClaimContext, bindings: tuple[RoutedBinding, ...], *, shell_only: bool = False) -> ReadyQueue:
        if registered_runner_id(ctx.identity) is None:
            return cls(ctx, bindings, _entries=[])  # nothing is claimed before the runner's first registration
        shell_checks = shell_capable(
            ctx.workspaces, [binding.workspace_id for binding in bindings], ctx.shell_runs.supervision
        )
        if shell_only and not shell_checks:
            return cls(ctx, bindings)

        try:
            # Quota limits the entry we can start, not the agent lineages we support.
            peeked = ctx.hub.peek_queue(
                ctx.capability_snapshot(),
                shell_checks=shell_checks,
                shell_only=shell_only,
                # The same knob `_next` reach-ahead already honors locally, sent per call
                # rather than read hub-side, so both dimensions get the identical policy.
                policy=QueueMatchPolicy.HOLD if ctx.config.queue_strict else QueueMatchPolicy.PASS_OVER,
                projects=[binding.project_id for binding in bindings],
                repository_targets=_honors_targets(ctx, bindings),
            )
        except HubClientError:
            return cls(ctx, bindings, _entries=[])
        # Older hubs can ignore the filter.
        entries = [
            entry
            for entry in peeked
            if (entry.shell_node and shell_checks) or (not entry.shell_node and not shell_only)
        ]
        return cls(ctx, bindings, _entries=entries)

    def claim_one(self) -> bool:
        """Claim and start one chunk. ``False`` when nothing more can be filled for this binding this tick;
        ``True`` when the caller should peek fresh, whether or not this one started."""
        if registered_runner_id(self.ctx.identity) is None:
            return False
        entry = self._next()
        if entry is None:
            return False
        if entry.chunk_id in pending_recovery_chunks(self.ctx.stores.binding_recovery):
            return False
        self.env_bound_workspace_id = None
        self.env_bound_project_id = None
        self._binding = next((b for b in self.bindings if b.project_id == entry.project_id), None)
        if self._binding is None:
            # Only a hub too old to narrow the peek answers a project outside the named ones; it would answer the
            # same entry again.
            _log.info(
                "peeked entry passed over — not a named project's",
                chunk_id=entry.chunk_id,
                entry_project_id=entry.project_id,
                binding_project_ids=[b.project_id for b in self.bindings],
            )
            return False
        chunk_id = entry.chunk_id
        # The workspace's pool is shared host-wide: from the held read to the recorded binding, no other runner may
        # draw from it (bzh:pool-acquisition-exclusive). A runner that cannot take the lock claims nothing this tick
        # rather than stall the leases its Advance step serves. The hub claim runs after, outside the lock.
        with self.ctx.workspaces.try_acquisition_lock(self._workspace_id()) as taken:
            if not taken:
                return False
            acquired = self._acquire(entry)
            if acquired is None:
                return False
            try:
                self._bind(entry, acquired)
            except EnvironmentHeldError as exc:
                self._refuse_held(entry, acquired, exc)
                return False
        try:
            outcome = self.ctx.hub.claim_route(self._route_claim(chunk_id, acquired))
        except HubClientError:
            # Ambiguous — the claim may or may not have committed. Releasing the binding here
            # could strand the chunk, so leave it; the next tick resolves it authoritatively.
            return False
        if outcome.won:
            self.ctx.chunk_views.invalidate(chunk_id)  # a later get() this tick sees the win
        disposition = claim_disposition(claim_verdict(outcome), strict=self.ctx.config.queue_strict)
        if disposition.drop_entry:
            self._entries.remove(entry)
        if disposition.release:
            _log.info(
                _CLAIM_LOSS_LOG[disposition.verdict],
                chunk_id=chunk_id,
                runner_name=self.ctx.config.runner_name,
                **claim_denial_fields(outcome),
            )
            release_held(
                chunk_id,
                environments=self.ctx.stores.environments,
                workspaces=self.ctx.workspaces,
                audit=self.ctx.host_stores.runner_audit,
                identity=self.ctx.identity,
                release=self.ctx.env_release,
            )
            return disposition.keep_filling
        assert outcome.claimed is not None  # a won claim carries its route
        _CP_AFTER_CLAIM.reached()
        # Stash the won claim's plaintext route token before spawning: every later
        # reader takes it out of the store, never off `outcome.claimed` directly.
        self.ctx.stores.tokens.set_route_token(chunk_id, token=outcome.claimed.route_token, at=self.ctx.clock.now())
        if _defers_to_open_decision(self.ctx, chunk_id, outcome.claimed.envelope):
            return True
        Spawner(self.ctx).enter_node(chunk_id, outcome.claimed.envelope, acquired, via="fill")
        return True

    def _next(self) -> QueueEntry | None:
        """Pick this runner's entry out of this fill's one peeked snapshot,
        left in place until ``claim_one()`` knows the outcome and drops it itself —
        a later ``claim_one()`` this same ``Fill.run()`` must not silently move past an
        entry whose outcome is still undetermined."""
        owned = self.ctx.stores.lease_record.active_lease_chunk_ids() | set(
            self.ctx.stores.environments.live_tenure_chunk_ids()
        )
        owned |= pending_recovery_chunks(self.ctx.stores.binding_recovery)
        if self.ctx.config.queue_strict:
            entry = pick_claim_entry(self._entries, strict=True)
            return entry if entry is not None and entry.chunk_id not in owned else None
        return pick_claim_entry([entry for entry in self._entries if entry.chunk_id not in owned], strict=False)

    def _workspace_id(self) -> str:
        """The workspace the entry in hand claims into — its project's binding's."""
        assert self._binding is not None  # claim_one() routes the entry before any step reads it
        return self._binding.workspace_id

    def _pool_held(self) -> list[EnvBinding]:
        """Every binding held in this binding's workspace's pool, by any runner of the host."""
        return self.ctx.host_stores.runner_audit.held_workspace_bindings(self._workspace_id())

    def _environments_wanted(self, entry: QueueEntry) -> int:
        return entry.environments_wanted

    def _acquire(self, entry: QueueEntry) -> list[AcquiredEnvironment] | None:
        held = list(dict.fromkeys(binding.environment_id for binding in self._pool_held()))
        provider = self.ctx.workspaces.acquisition_provider(self._workspace_id())
        if provider is None:
            # The binding's workspace is retired or not the host's: it serves no new claim.
            _log.info("acquire skipped — the binding's workspace takes no acquisition", chunk_id=entry.chunk_id)
            return None
        _CP_BEFORE_ACQUIRE.reached()
        try:
            return provider.acquire(
                entry.chunk_id, self._environments_wanted(entry), held, entry.repository_targets or ()
            )
        except EnvironmentPreparationError as exc:
            # Not capacity — a reset-on-acquire step failed. The provider aborted rather than
            # hand over a half-reset env, so the chunk waits for a fixed workspace.
            _log.error(
                "environment preparation failed at FILL",
                chunk_id=entry.chunk_id,
                environment_id=exc.environment_id,
                step=exc.step,
                detail=str(exc),
            )
            # No lease exists yet (the chunk is not claimed), so this is a chunk-scoped
            # `command-failed`.
            OutboundFacts(self.ctx).command_failed(
                chunk_id=entry.chunk_id,
                lease_id=None,
                node_name=None,
                command=f"environment preparation step: {exc.step}",
                stderr_tail=str(exc),
            )
            return None
        except WorkspaceAcquisitionError:
            _log.info("acquire refused — env-bound this tick", chunk_id=entry.chunk_id)
            if entry.environments_wanted <= 1:
                self.env_bound_workspace_id = self._workspace_id()
            else:
                self.env_bound_project_id = entry.project_id
            return None  # env capacity exhausted; the chunk waits

    def _bind(self, entry: QueueEntry, acquired: list[AcquiredEnvironment]) -> None:
        """Bind locally BEFORE claiming at the hub: without a local trace, a crash after a won
        claim would strand the chunk with nothing on this side to drive or reap. Each binding
        names the workspace it was acquired from and the entry's project (``None`` when the hub sent none), with the
        repository targets its environment was prepared at."""
        chunk_id = entry.chunk_id
        _CP_AFTER_ACQUIRE.reached()
        runner_id = registered_runner_id(self.ctx.identity)
        assert runner_id is not None  # claim_one refuses acquisition before registration
        require_unheld(
            runner_id,
            chunk_id,
            [env.environment_id for env in acquired],
            self.ctx.host_stores.runner_audit.held_workspace_bindings_with_runner(self._workspace_id()),
        )
        now = self.ctx.clock.now()
        self.ctx.stores.environments.record_bindings(
            chunk_id=chunk_id,
            environments=acquired,
            bound_at=now,
            workspace_id=self._workspace_id(),
            project_id=entry.project_id,
            targets=entry.repository_targets or (),
        )
        for env in acquired:
            if self.ctx.events is not None:
                self.ctx.events.publish_environment_changed(chunk_id, env.environment_id, cause="bound")
        _CP_AFTER_BIND.reached()

    def _refuse_held(self, entry: QueueEntry, acquired: list[AcquiredEnvironment], exc: EnvironmentHeldError) -> None:
        """The provider handed back an environment another runner or chunk still holds: record no binding,
        give back every acquired environment no other one holds, and drop the entry so the rest
        of the tick still runs. A held environment stays with its holder — releasing it at the
        provider would free it under that claim."""
        _log.error(
            "acquired an environment another runner or chunk holds — binding refused",
            chunk_id=entry.chunk_id,
            environment_id=exc.environment_id,
            holder_chunk_id=exc.holder_chunk_id,
        )
        runner_id = registered_runner_id(self.ctx.identity)
        assert runner_id is not None  # claim_one refuses acquisition before registration
        releasable = set(
            releasable_after_refusal(
                runner_id,
                entry.chunk_id,
                [env.environment_id for env in acquired],
                self.ctx.host_stores.runner_audit.held_workspace_bindings_with_runner(self._workspace_id()),
            )
        )
        self.ctx.env_release.release_binding(
            entry.chunk_id, self._workspace_id(), [env for env in acquired if env.environment_id in releasable]
        )
        self._entries.remove(entry)

    def _route_claim(self, chunk_id: str, acquired: list[AcquiredEnvironment]) -> ClaimRequest:
        return ClaimRequest(
            chunk_id=chunk_id,
            workspace_id=self._workspace_id(),
            environment_ids=[env.environment_id for env in acquired],
            shell_checks=shell_capable(self.ctx.workspaces, (self._workspace_id(),), self.ctx.shell_runs.supervision),
            repository_targets=_prepared_targets(self.ctx, chunk_id),
        )


@dataclass(frozen=True)
class InterruptedClaims:
    """Reconcile bindings left in the bind→claim→spawn window: recover a lease-less node entry
    this runner owns, or release an orphan (``interrupted_claim_move``)."""

    ctx: ClaimContext

    def reconcile(self, *, braked: bool = False) -> None:
        """Reconcile every held binding with no active lease. ``braked`` — the runner is held back from new claims, by
        a brake or by the throttle gate declining one."""
        runner_id = registered_runner_id(self.ctx.identity)
        if runner_id is None:
            return
        requeue_pending = self.ctx.stores.requeue.pending_requeue_chunk_ids()  # one read per FILL, not per chunk
        # One read before the loop, not one `active_lease_for_chunk` per chunk
        # (`bzh:bulk-reconstitution`) — safe because each iteration only mutates its own chunk.
        active_chunk_ids = self.ctx.stores.lease_record.active_lease_chunk_ids()
        active_chunk_ids |= pending_recovery_chunks(self.ctx.stores.binding_recovery)
        # Likewise one read for every held binding, grouped by chunk, not one per held chunk.
        bindings_by_chunk = group_bindings_by_chunk(self.ctx.stores.environments.held_bindings())
        # A chunk a live worker holds is REAP/ADVANCE's, not this sweep's.
        interrupted = {c: b for c, b in bindings_by_chunk.items() if c not in active_chunk_ids}
        # Read once over every interrupted chunk rather than per chunk the adopt arm reaches —
        # the over-read costs no statement.
        takeovers = self.ctx.stores.takeover.open_takeovers_for(interrupted)
        escalations = self.ctx.stores.escalations.open_escalations_for(interrupted)
        latest_epochs = self.ctx.stores.lease_record.latest_epochs(interrupted)
        in_tenure = self.ctx.stores.lease_record.leases_in_binding_tenure(
            {c: min(binding.bound_at for binding in b) for c, b in interrupted.items()}
        )
        for chunk_id, bindings in interrupted.items():
            self._reconcile_one(
                chunk_id,
                bindings,
                runner_id=runner_id,
                requeued=chunk_id in requeue_pending,
                braked=braked,
                takeover=takeovers.get(chunk_id),
                open_escalation=escalations.get(chunk_id),
                local_epoch=latest_epochs.get(chunk_id, 0),
                lease_in_binding_tenure=chunk_id in in_tenure,
            )

    def _reconcile_one(
        self,
        chunk_id: str,
        bindings: list[EnvBinding],
        *,
        runner_id: str,
        requeued: bool,
        braked: bool,
        takeover: OpenTakeover | None,
        open_escalation: ParkedEscalation | None,
        local_epoch: int,
        lease_in_binding_tenure: bool,
    ) -> None:
        try:
            view = self.ctx.chunk_views.get(chunk_id)
        except ChunkNotFoundError:
            self._release(chunk_id, "hub reports interrupted-claim chunk unknown — releasing envs")
            return
        except HubClientError:
            return  # hub unreachable — the binding is durable; retry next tick
        # An open human takeover protects its workdir even after a requeue mark.
        if requeued and takeover is not None:
            return
        if view.status != ChunkStatus.RUNNING:
            takeover = None
        move = interrupted_claim_move(view, runner_id=runner_id, requeued=requeued, braked=braked, takeover=takeover)
        if move is InterruptedClaimMove.RECLAIM and view.environments_wanted is None:
            return
        if move is InterruptedClaimMove.RECLAIM and (
            len(bindings) != view.environments_wanted
            or len({binding.environment_id for binding in bindings}) != len(bindings)
            or len({binding.workspace_id for binding in bindings}) != 1
        ):
            self._release(chunk_id, "releasing incomplete unclaimed binding")
            return
        if move is InterruptedClaimMove.RECLAIM:
            held = [
                row
                for workspace_id in {b.workspace_id for b in bindings if b.workspace_id is not None}
                for row in self.ctx.host_stores.runner_audit.held_workspace_bindings_with_runner(workspace_id)
            ]
            try:
                require_unheld(runner_id, chunk_id, [b.environment_id for b in bindings], held)
            except EnvironmentHeldError:
                self._release(chunk_id, "releasing binding held by another runner or chunk")
                return
        if move in (InterruptedClaimMove.ADOPT, InterruptedClaimMove.RESUME_REQUEUED) and (
            view.route_environment_ids is None
            or view.route_workspace_id is None
            or len(view.route_environment_ids) != len(bindings)
            or set(view.route_environment_ids) != {binding.environment_id for binding in bindings}
            or any(binding.workspace_id != view.route_workspace_id for binding in bindings)
        ):
            self._recover_mismatched_route(chunk_id, view)
            return
        if move is InterruptedClaimMove.HOLD_TAKEN_OVER and takeover is not None:
            _log.debug(
                "holding interrupted claim — an open takeover holds the workdir",
                chunk_id=chunk_id,
                takeover_id=takeover.takeover_id,
            )
            return
        if move is InterruptedClaimMove.HOLD_STATUS_UNRECOGNIZED:
            _log.warning(
                "holding interrupted claim — chunk status not recognized", chunk_id=chunk_id, status=str(view.status)
            )
            return
        if move is InterruptedClaimMove.RESUME_REQUEUED:
            self._resume_requeued(chunk_id, view.latest_epoch, bindings)
        elif move is InterruptedClaimMove.ADOPT:
            if owns_node_entry(
                view,
                local_epoch=local_epoch,
                open_escalation_epoch=open_escalation.epoch if open_escalation is not None else None,
                lease_in_binding_tenure=lease_in_binding_tenure,
            ):
                self.adopt(chunk_id, view, bindings)
        elif move is InterruptedClaimMove.RECLAIM:
            self.reclaim(chunk_id, bindings)  # claim never landed — claim now, reuse the binding
        elif move is InterruptedClaimMove.RELEASE_REQUEUED_ELSEWHERE:
            self._release(chunk_id, "releasing binding — chunk requeued locally but no longer routed here")
        elif move is InterruptedClaimMove.RELEASE_OTHER_RUNNER:
            self._release(chunk_id, "releasing binding — another runner won the chunk")
        elif move is InterruptedClaimMove.RELEASE_NO_ROUTE:
            self._release(
                chunk_id,
                "releasing binding — hub reports no live route in a non-ready, non-running state",
                hub_status=str(view.status),
            )

    def adopt(self, chunk_id: str, view: ChunkState, bindings: list[EnvBinding]) -> None:
        """Spawn the current node for a claimed chunk whose spawn never minted a lease.

        The route is confirmed and the binding held, but no lease was ever minted, so recovery is
        a spawn of the current node from its idempotent envelope. Also the route-token recovery
        path: the adopted window spans the claim response, so a missing token re-keys here (#84b)."""
        records = self.ctx.stores.lease_record
        latest = records.latest_lease_for_chunk(chunk_id)
        closed_as = records.closure_reason(latest.lease_id) if latest is not None else None
        if latest is not None and latest.pid is None and (view.latest_epoch or 0) <= latest.epoch:
            route_id = records.shell_route_id(latest.lease_id)
            if route_id and view.route_id != route_id:
                return  # do not re-key or adopt a previous route's working directory
            if route_id and closed_as in (LeaseClosureReason.FAILED, LeaseClosureReason.REAPED):
                if latest.lease_id not in self.ctx.stores.outbound.pending_submission_lease_ids():
                    Attempt(self.ctx, latest).recover_shell_retry(route_id)
                return
        if self.ctx.stores.tokens.route_token(chunk_id) is None:
            try:
                rekeyed = self.ctx.hub.rekey_route_token(chunk_id)
            except (ChunkNotFoundError, ChunkEndedError):
                self._unknown(chunk_id, "adopted")
                return
            except HubClientError:
                return  # hub unreachable — the binding is durable; retry next tick
            self.ctx.chunk_views.invalidate(chunk_id)  # named alongside the other writes
            self.ctx.stores.tokens.set_route_token(chunk_id, token=rekeyed, at=self.ctx.clock.now())
        envelope = self._envelope(chunk_id, "adopted", view.latest_epoch)
        if envelope is None:
            return
        if view.latest_epoch is not None and offer_between_steps(
            self.ctx, envelope, epoch=view.latest_epoch, via="adopt"
        ):
            return
        acquired = Environments(bindings).acquired
        if adopt_enters_node(latest, closed_as, view, envelope.node.node_id):
            _log.info("adopting held claim — entering its current node", chunk_id=chunk_id)
            Spawner(self.ctx).enter_node(chunk_id, envelope, acquired, via="adopt")
            return
        _log.info("adopting interrupted claim — spawning current node", chunk_id=chunk_id)
        Spawner(self.ctx).spawn_carrying_owner(
            chunk_id, envelope, acquired, via="adopt", carried_owner=recovery_owner(latest)
        )

    def _resume_requeued(self, chunk_id: str, latest_epoch: int | None, bindings: list[EnvBinding]) -> None:
        """Spawn a fresh attempt at the chunk's current node — its local hold is cleared (#53).

        The hold-clearing fact is already durable when this runs (``bzh:crash-exemptions-runner``). The
        retry budget is **carried, not reset** — an ordinary mint against the node's existing
        ``retries_max``, so a requeue buys exactly one more try."""
        envelope = self._envelope(chunk_id, "requeued", latest_epoch)
        if envelope is None:
            return
        _log.info("resuming requeued chunk — spawning current node", chunk_id=chunk_id)
        Spawner(self.ctx).spawn_carrying_owner(
            chunk_id,
            envelope,
            Environments(bindings).acquired,
            via="requeue-resume",
            carried_owner=self._latest_owner(chunk_id),
        )

    def reclaim(self, chunk_id: str, bindings: list[EnvBinding]) -> None:
        """Complete a claim whose hub POST never landed — claim now, reusing the held binding.

        The environment was bound but the claim never landed, so the chunk still reads ``ready``.
        The route is claimed with the environment already held rather than re-acquired; a lost
        race releases the binding."""
        envs = Environments(bindings).acquired
        workspace_id = self.ctx.workspaces.held(bindings[0].workspace_id, self.ctx.config.bound_workspace_ids)
        claim = ClaimRequest(
            chunk_id=chunk_id,
            workspace_id=workspace_id,
            environment_ids=[b.environment_id for b in bindings],
            shell_checks=shell_capable(self.ctx.workspaces, (workspace_id,), self.ctx.shell_runs.supervision),
            repository_targets=_prepared_targets(self.ctx, chunk_id),
        )
        try:
            outcome = self.ctx.hub.claim_route(claim)
        except HubClientError:
            return  # hub unreachable — the binding is durable; retry next tick
        if outcome.won:
            self.ctx.chunk_views.invalidate(chunk_id)  # a later get() this tick sees the win
        verdict = reclaim_verdict(outcome)
        if verdict is ClaimVerdict.PAUSED:
            # Refused outright because the hub refuses this runner, not lost to another runner.
            self._release(
                chunk_id, "interrupted claim denied — the hub refused this runner", **claim_denial_fields(outcome)
            )
            return
        if verdict is ClaimVerdict.LOST:
            self._release(chunk_id, "interrupted claim not won — releasing binding", **claim_denial_fields(outcome))
            return
        assert outcome.claimed is not None  # a won claim carries its route
        _log.info("re-claimed interrupted chunk — spawning current node", chunk_id=chunk_id)
        # A reclaim is a fresh claim, so its token overwrites whatever this chunk's row held
        # before — a fresh claim always wins.
        self.ctx.stores.tokens.set_route_token(chunk_id, token=outcome.claimed.route_token, at=self.ctx.clock.now())
        if _defers_to_open_decision(self.ctx, chunk_id, outcome.claimed.envelope):
            return
        Spawner(self.ctx).spawn_carrying_owner(
            chunk_id, outcome.claimed.envelope, envs, via="reclaim", carried_owner=self._latest_owner(chunk_id)
        )

    def _latest_owner(self, chunk_id: str) -> str | None:
        """The chunk's most recently minted lease's own owner, if it has one yet — proposed to a
        recovery spawn, which keeps it only while the deciding envelope still admits it, so it
        never falls back to the default harness under a chunk this runner already minted under
        another owner. ``None`` for a chunk with no prior mint, the genuinely fresh case a
        caller's own default is free to decide."""
        return recovery_owner(self.ctx.stores.lease_record.latest_lease_for_chunk(chunk_id))

    def _envelope(self, chunk_id: str, what: str, latest_epoch: int | None) -> Envelope | None:
        try:
            with self._under_latest_step(chunk_id, latest_epoch):
                return self.ctx.hub.get_envelope(chunk_id)
        except (ChunkNotFoundError, ChunkEndedError):
            self._unknown(chunk_id, what)
            return None
        except HubClientError:
            return None  # hub unreachable — the binding is durable; retry next tick

    def _under_latest_step(self, chunk_id: str, latest_epoch: int | None) -> AbstractContextManager[None]:
        epoch = latest_epoch or self.ctx.stores.lease_record.latest_epoch(chunk_id)
        if not epoch:
            return nullcontext()
        return self.ctx.tracer.under(step_root(StepKey.attempt(chunk_id, epoch)))

    def _unknown(self, chunk_id: str, what: str) -> None:
        self._release(chunk_id, "hub reports chunk unknown or ended — releasing envs", what=what)

    def _release(self, chunk_id: str, message: str, **fields: object) -> None:
        _log.info(message, chunk_id=chunk_id, **fields)
        release_held(
            chunk_id,
            environments=self.ctx.stores.environments,
            workspaces=self.ctx.workspaces,
            audit=self.ctx.host_stores.runner_audit,
            identity=self.ctx.identity,
            release=self.ctx.env_release,
        )

    def _recover_mismatched_route(self, chunk_id: str, view: ChunkState) -> None:
        if view.route_id is None:
            return
        try:
            with self._under_latest_step(chunk_id, view.latest_epoch):
                envelope = self.ctx.hub.get_envelope(chunk_id)
            if envelope.node.mode == "shell":
                # A lost claim response may also have lost the token needed to report the escalation.
                token = self.ctx.hub.rekey_route_token_for_recovery(chunk_id, route_id=view.route_id)
                self.ctx.stores.tokens.set_route_token(chunk_id, token=token, at=self.ctx.clock.now())
                Spawner(self.ctx).quarantine_shell_handoff(chunk_id, envelope)
                return
        except HubClientError:
            return  # Leave the binding intact until the destination and route can be proved.
        if view.route_environment_ids is not None and view.route_workspace_id is not None:
            BindingRecoverySweep(self.ctx).begin_release(chunk_id, view, kind="incomplete-binding")
