"""Lifecycle's decisions — what happens to a held chunk and its leases, decided over loaded values.

Every function here takes plain values (the current instant included, never a clock) and returns a
decision: which move to make, which record to write, or whether a gate admits. The steps and services
under ``lifecycle/`` and ``loop/`` read the store and the hub, call these, and carry the decision out.
"""

from __future__ import annotations

from collections.abc import Container, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, Protocol

from winter_fleet.foundation.chunk_status import TERMINAL_STATUSES, ChunkStatus
from winter_fleet.foundation.escalation_causes import EscalationCause
from winter_fleet.foundation.leases import LeaseClosureReason, LeaseState
from winter_fleet.foundation.node_steps import ApplyOutcome
from winter_fleet.foundation.roles import domain_model
from winter_fleet.foundation.runner_event_types import LeaseChangeCause
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.runner.environments.repository import EnvBinding, OpenLeaseHold
from winter_fleet.runner.hub.client import QueueEntry
from winter_fleet.runner.leases.closure import ESCALATION_MINT
from winter_fleet.runner.leases.model import Lease
from winter_fleet.runner.lifecycle.route_binding import holds_route
from winter_fleet.runner.node_steps.chunk_state import ChunkGate, ChunkSpend, ChunkState
from winter_fleet.runner.node_steps.envelope import Envelope, EnvelopeNode
from winter_fleet.runner.throttle.pause import PausePark, needs_pause_park

if TYPE_CHECKING:
    from winter_fleet.runner.harness.identity import SessionReference
    from winter_fleet.runner.hub.client import HubQuestion, RouteClaimOutcome
    from winter_fleet.runner.leases.elicitation import PendingElicitation
    from winter_fleet.runner.leases.escalations import ParkedEscalation
    from winter_fleet.runner.lifecycle.takeover import OpenTakeover

# --------------------------------------------------------------------------------------------- #
# Lease moves — which move is legal from which lease state, and which wait out the local brake.
# --------------------------------------------------------------------------------------------- #


class LeaseMove(StrEnum):
    """Every move an attempt makes on its lease."""

    #: Close a failed attempt and mint a retry at the same node.
    RETRY = "retry"
    #: Close and escalate — retries exhausted, an unresolvable owner, or the spend cap.
    ESCALATE = "escalate"
    #: Close an unspawned lease as reaped (crash residue with no live work).
    REAP_UNSPAWNED = "reap-unspawned"
    #: Kill a stalled live worker and fail its attempt.
    REAP_STALLED = "reap-stalled"
    #: Kill a live worker past its time limit and fail its attempt.
    REAP_OVER_LIMIT = "reap-over-limit"
    #: Close as released — the hub routes the chunk elsewhere, or no longer knows it.
    ABANDON = "abandon"
    #: Interrupt the worker and park on an operator pause; the claim is kept.
    PARK_PAUSED = "park-paused"
    #: Park an exited, usage-limited generation in place.
    PARK_USAGE_LIMITED = "park-usage-limited"
    #: Kill and close a lease an operator restart fenced out; the claim is kept.
    PREEMPT = "preempt"
    #: Close after the hub applied the attempt's completion or decision.
    CLOSE_APPLIED = "close-applied"
    #: Start a process for the lease — a wake, a resume, a judge launch, or a fresh spawn.
    START_PROCESS = "start-process"


#: Only enforced legality: a pause parks a spawned lease (:func:`lease_reconcile_move`); other moves decide their own.
LEASE_MOVES: Mapping[LeaseState, frozenset[LeaseMove]] = MappingProxyType(
    {
        "spawning": frozenset(),
        "running": frozenset({LeaseMove.PARK_PAUSED}),
        "stale": frozenset({LeaseMove.PARK_PAUSED}),
        "exited": frozenset({LeaseMove.PARK_PAUSED}),
        "parked": frozenset({LeaseMove.PARK_PAUSED}),
        "backing-off": frozenset({LeaseMove.PARK_PAUSED}),
        "closed": frozenset(),
    }
)

#: Moves the brake defers; a flushed escalation cannot be retracted when the brake lifts.
BRAKE_DEFERRED_MOVES: frozenset[LeaseMove] = frozenset(
    {
        LeaseMove.RETRY,
        LeaseMove.ESCALATE,
        LeaseMove.REAP_STALLED,
        LeaseMove.REAP_OVER_LIMIT,
        LeaseMove.START_PROCESS,
    }
)


def lease_move_legal(state: LeaseState, move: LeaseMove) -> bool:
    """Whether ``move`` is legal from a lease in ``state``."""
    return move in LEASE_MOVES[state]


def brake_defers(move: LeaseMove) -> bool:
    """Whether the runner's own brake holds ``move`` back until it lifts."""
    return move in BRAKE_DEFERRED_MOVES


def spawned(lease: Lease) -> bool:
    """A lease is spawned once its worker's pid and session are both recorded."""
    return lease.pid is not None and lease.session_id is not None


def routed_away(view: ChunkState, runner_id: str) -> bool:
    """The hub no longer routes the chunk to this runner."""
    return view.route_runner_id != runner_id


# --------------------------------------------------------------------------------------------- #
# Takeover holds and the fence.
# --------------------------------------------------------------------------------------------- #


@domain_model
@dataclass(frozen=True)
class TakeoverHolds:
    """Every open takeover, as one skip: a lease or chunk any of them holds
    (``OpenTakeover.holds``)."""

    takeovers: tuple[OpenTakeover, ...] = ()

    @classmethod
    def of(cls, takeovers: Iterable[OpenTakeover]) -> TakeoverHolds:
        return cls(tuple(takeovers))

    def holds(self, chunk_id: str, epoch: int | None) -> bool:
        return any(takeover.holds(chunk_id, epoch) for takeover in self.takeovers)

    def holds_lease(self, lease: _FenceRef) -> bool:
        return self.holds(lease.chunk_id, lease.epoch)

    def covers(self, chunk_id: str) -> bool:
        """Some open takeover names the chunk, at whatever epoch."""
        return any(takeover.chunk_id == chunk_id for takeover in self.takeovers)


class _FenceRef(Protocol):
    """The two facts :class:`Fenced` needs — from a live lease or a closed one behind an open
    escalation, nothing else."""

    @property
    def chunk_id(self) -> str: ...

    @property
    def epoch(self) -> int: ...


@domain_model
@dataclass(frozen=True)
class Fenced:
    """Whether the hub has moved a chunk out from under a reference epoch still held here — an
    active lease or a closed one behind an open escalation.

    The signal is the fence itself: an epoch above the reference's, or a restart AT it. A takeover
    holding the reference is the one place a higher one is somebody else's business."""

    takeovers: TakeoverHolds

    def out(self, view: ChunkState, ref: _FenceRef) -> bool:
        if self.takeovers.holds_lease(ref):
            return False
        if view.latest_epoch is not None and view.latest_epoch > ref.epoch:
            return True
        # A restart mints one above the newest epoch THE HUB knows, which excludes a reference whose
        # own mint is still buffered here — so it can land LEVEL with what it displaces.
        return any(epoch >= ref.epoch for epoch in view.restart_epochs)


# --------------------------------------------------------------------------------------------- #
# Claiming off the ready queue, and recovering an interrupted claim.
# --------------------------------------------------------------------------------------------- #


def pick_claim_entry(entries: Sequence[QueueEntry], *, strict: bool) -> QueueEntry | None:
    """The entry to claim next: strict holds at a blocked head; pass-over takes the first unblocked."""
    if not entries:
        return None
    if strict:
        head = entries[0]
        return None if head.blocked is not None else head
    return next((entry for entry in entries if entry.blocked is None), None)


class ClaimVerdict(StrEnum):
    """What a route claim came to."""

    WON = "won"
    #: The runner is paused at the hub — refused outright.
    PAUSED = "paused"
    #: The chunk is no longer claimable (ended, not ready, paused, or held for a person).
    NOT_CLAIMABLE = "not-claimable"
    #: An unmet prerequisite.
    DEPENDENCY = "dependency"
    #: The runner cannot serve the chunk.
    INCOMPATIBLE = "incompatible"
    #: Another runner won the race.
    LOST = "lost"


@domain_model
@dataclass(frozen=True)
class ClaimDisposition:
    """What follows one claim: whether the peeked entry leaves the snapshot, whether the
    binding is released, and whether claiming continues."""

    verdict: ClaimVerdict
    drop_entry: bool
    release: bool
    keep_filling: bool


def claim_verdict(outcome: RouteClaimOutcome) -> ClaimVerdict:
    if outcome.denied_paused is not None:
        return ClaimVerdict.PAUSED
    if outcome.denied_terminal is not None:
        return ClaimVerdict.NOT_CLAIMABLE
    if outcome.denied_dependency is not None:
        return ClaimVerdict.DEPENDENCY
    if outcome.denied_incompatible is not None:
        return ClaimVerdict.INCOMPATIBLE
    if outcome.conflict is not None or outcome.claimed is None:
        return ClaimVerdict.LOST
    return ClaimVerdict.WON


def claim_denial_fields(outcome: RouteClaimOutcome) -> dict[str, str]:
    """What the hub said when it refused a claim, as log fields — the 403 runner refusal's ``detail``
    (paused, retired, or unregistered at the hub), the status-carrying 409's ``status`` and ``detail``
    (an ended chunk, or one not ready yet), and the incompatible 409's ``reason`` and ``detail`` (the
    capabilities, or the chunk's project, which the detail names); nothing for any other outcome."""
    if outcome.denied_paused is not None:
        return {"detail": outcome.denied_paused.detail}
    if outcome.denied_terminal is not None:
        return {"status": outcome.denied_terminal.status, "detail": outcome.denied_terminal.detail}
    if outcome.denied_incompatible is not None:
        return {"reason": str(outcome.denied_incompatible.reason), "detail": outcome.denied_incompatible.detail}
    return {}


def claim_disposition(verdict: ClaimVerdict, *, strict: bool) -> ClaimDisposition:
    """A paused denial stops filling — every later claim this tick would be refused the same way.
    A dependency block under strict keeps its entry so the next attempt holds at this head; every
    other loss releases the binding and moves on."""
    strict_hold = strict and verdict is ClaimVerdict.DEPENDENCY
    return ClaimDisposition(
        verdict=verdict,
        drop_entry=not strict_hold,
        release=verdict is not ClaimVerdict.WON,
        keep_filling=verdict is not ClaimVerdict.PAUSED and not strict_hold,
    )


def reclaim_verdict(outcome: RouteClaimOutcome) -> ClaimVerdict:
    """A reclaim reuses a binding left by an interrupted claim. Only a paused denial reads apart;
    a chunk no longer claimable, a dependency block, and an incompatible runner all mean the claim
    is not this runner's to make, the same as losing the race."""
    verdict = claim_verdict(outcome)
    if verdict in (ClaimVerdict.WON, ClaimVerdict.PAUSED):
        return verdict
    return ClaimVerdict.LOST


def shell_retry_still_owned(view: ChunkState, lease: Lease, *, runner_id: str, route_id: str) -> bool:
    """A denied mint advanced only the local epoch. The same live route can still owe its retry."""
    return (
        view.status == ChunkStatus.RUNNING
        and view.route_runner_id == runner_id
        and view.route_id == route_id
        and view.pause is None
        and view.decision is None
        and (view.latest_epoch or 0) <= lease.epoch
        and not any(epoch >= lease.epoch for epoch in view.restart_epochs)
    )


def owns_node_entry(
    view: ChunkState,
    *,
    local_epoch: int,
    open_escalation_epoch: int | None,
    lease_in_binding_tenure: bool,
) -> bool:
    """Whether FILL, not ADVANCE, spawns a running chunk's lease-less current node.

    ADVANCE enters a strictly newer hub epoch through the node's declared session. FILL keeps the
    runner's own epoch (unless an escalation it raised there is still unflushed), the current restart
    entry, and a first claim with no lease in this binding tenure."""
    hub_epoch = view.latest_epoch
    if hub_epoch == local_epoch:
        return open_escalation_epoch != local_epoch
    if hub_epoch is not None and hub_epoch > local_epoch and hub_epoch in view.restart_epochs:
        return True
    return not lease_in_binding_tenure


class InterruptedClaimMove(StrEnum):
    """What becomes of a binding with no active lease behind it."""

    #: Spawn the current node for a requeued chunk.
    RESUME_REQUEUED = "resume-requeued"
    #: Spawn the current node for a claim whose spawn never minted a lease, when :func:`owns_node_entry` holds.
    ADOPT = "adopt"
    #: Claim again, reusing the binding — the claim never landed.
    RECLAIM = "reclaim"
    #: Release — requeued here, but routed elsewhere now.
    RELEASE_REQUEUED_ELSEWHERE = "release-requeued-elsewhere"
    #: Release — another runner won the chunk.
    RELEASE_OTHER_RUNNER = "release-other-runner"
    #: Release — no live route, and neither claimable nor ours.
    RELEASE_NO_ROUTE = "release-no-route"
    #: Keep the binding and look again next tick.
    HOLD = "hold"
    #: Keep the binding — a requeue waits on a chunk status this build cannot read.
    HOLD_STATUS_UNRECOGNIZED = "hold-status-unrecognized"
    #: Keep the binding — an adopt a person's open takeover holds the workdir against.
    HOLD_TAKEN_OVER = "hold-taken-over"
    RELEASE_INCOMPLETE = "release-incomplete"
    RELEASE_CONFLICT = "release-conflict"
    RECOVER_MISMATCH = "recover-mismatch"


def _interrupted_binding_move(
    move: InterruptedClaimMove, view: ChunkState, bindings: Sequence[EnvBinding], *, conflict: bool = False
) -> InterruptedClaimMove:
    """Resolve binding-specific holds and releases after the route-level move."""
    if move is InterruptedClaimMove.RECLAIM:
        if view.environments_wanted is None:
            return InterruptedClaimMove.HOLD
        if (
            len(bindings) != view.environments_wanted
            or len({binding.environment_id for binding in bindings}) != len(bindings)
            or len({binding.workspace_id for binding in bindings}) != 1
        ):
            return InterruptedClaimMove.RELEASE_INCOMPLETE
        if conflict:
            return InterruptedClaimMove.RELEASE_CONFLICT
    if move in (InterruptedClaimMove.ADOPT, InterruptedClaimMove.RESUME_REQUEUED):
        if view.route_environment_ids is None or view.route_workspace_id is None:
            return InterruptedClaimMove.RECOVER_MISMATCH
        if not holds_route(view, bindings):
            return InterruptedClaimMove.RECOVER_MISMATCH
    return move


def _interrupted_claim_route_move(
    view: ChunkState,
    *,
    runner_id: str,
    requeued: bool,
    braked: bool,
    takeover: OpenTakeover | None = None,
) -> InterruptedClaimMove:
    """A pending requeue outranks everything; it resumes only once the chunk is neither paused, nor
    ended, nor in a status this build cannot read, the mark left pending meanwhile. A resolved gate
    keeps its route live and is left to ADVANCE. A running chunk routed here is adopted — when FILL
    owns its node entry, a check against local epochs made only for this arm; a ready one is claimed
    again unless a brake or the throttle gate holds new claims. An adopt holds while ``takeover`` holds the chunk at the
    hub's latest epoch — it would spawn into the person's workdir; no other arm reads the takeover."""
    if requeued and takeover is not None:
        return InterruptedClaimMove.HOLD_TAKEN_OVER
    ours = view.route_runner_id == runner_id
    if requeued:
        if not ours:
            return InterruptedClaimMove.RELEASE_REQUEUED_ELSEWHERE
        if view.pause is not None or view.status in TERMINAL_STATUSES or view.status == ChunkStatus.PAUSED:
            return InterruptedClaimMove.HOLD
        if isinstance(view.status, Unrecognized):
            return InterruptedClaimMove.HOLD_STATUS_UNRECOGNIZED
        return InterruptedClaimMove.RESUME_REQUEUED
    if view.decision is not None:
        return InterruptedClaimMove.HOLD
    if view.status == ChunkStatus.RUNNING and ours:
        if takeover is not None and takeover.holds(view.chunk_id, view.latest_epoch):
            return InterruptedClaimMove.HOLD_TAKEN_OVER
        return InterruptedClaimMove.ADOPT
    if view.status == ChunkStatus.READY:
        return InterruptedClaimMove.HOLD if braked else InterruptedClaimMove.RECLAIM
    if view.route_runner_id is not None and not ours:
        return InterruptedClaimMove.RELEASE_OTHER_RUNNER
    if view.route_runner_id is None:
        return InterruptedClaimMove.RELEASE_NO_ROUTE
    return InterruptedClaimMove.HOLD


def interrupted_claim_move(
    view: ChunkState,
    *,
    runner_id: str,
    requeued: bool,
    braked: bool,
    takeover: OpenTakeover | None = None,
    bindings: Sequence[EnvBinding] | None = None,
    conflict: bool = False,
) -> InterruptedClaimMove:
    """Decide an interrupted claim, including binding outcomes when the bindings are loaded."""
    move = _interrupted_claim_route_move(view, runner_id=runner_id, requeued=requeued, braked=braked, takeover=takeover)
    return _interrupted_binding_move(move, view, bindings, conflict=conflict) if bindings is not None else move


def recovery_owner(latest: Lease | None) -> str | None:
    """The owner a recovery spawn proposes to mint under: the chunk's latest lease's own owner, else
    none — the genuinely fresh case the caller's default decides. Only a proposal: the spawn keeps it
    while the deciding envelope admits it (``carried_owner_move``)."""
    return latest.harness_id if latest is not None else None


def adopt_enters_node(latest: Lease | None, latest_closure_reason: str | None, view: ChunkState, node_id: str) -> bool:
    """Whether FILL's adopt enters ``node_id`` as a node entry, through its declared session and harness selection,
    not under the latest owner: the latest lease ran another node, or ran this one and closed ``transitioned`` (a
    next node held over a chunk pause, or an entry interrupted before its mint). A restart entry starts its node
    afresh, never continuing the session it restarted from."""
    restart_entry = view.latest_epoch is not None and view.latest_epoch in view.restart_epochs
    if latest is None or restart_entry:
        return False
    return latest.node_id != node_id or latest_closure_reason == LeaseClosureReason.TRANSITIONED


def claim_carries_decision(view: ChunkState, node_id: str) -> bool:
    """Whether a freshly won claim on ``node_id`` inherits a gate decision its node visit already opened — a
    chunk detached or released at a gate keeps its decision, so the claimant leaves the node unentered for
    the held-chunk drive to hold or resolve, whatever its own ``gates`` are."""
    decision = view.decision
    return decision is not None and decision.node_id == node_id and not decision.transitioned


# --------------------------------------------------------------------------------------------- #
# Minting a lease.
# --------------------------------------------------------------------------------------------- #


class MintOwnerSource(StrEnum):
    """Where a mint's owner comes from, in precedence order."""

    RESUME = "resume"
    EXPLICIT = "explicit"
    SELECT = "select"
    DEFAULT = "default"


def mint_owner_source(
    resume_from: SessionReference | None, harness_id: str | None, node: EnvelopeNode
) -> MintOwnerSource:
    """A resumed session's owner, then an explicit carried owner (a retry or a recovery), then
    selection among the node's acceptable set, then the runner's default."""
    if resume_from is not None:
        return MintOwnerSource.RESUME
    if harness_id is not None:
        return MintOwnerSource.EXPLICIT
    if node.session_harnesses:
        return MintOwnerSource.SELECT
    return MintOwnerSource.DEFAULT


def next_lease_epoch(local_latest: int, hub_floor: int) -> int:
    """One above both floors: the local fence alone is 0 for a chunk this runner never drove, so a
    migrated chunk would otherwise mint below what the hub already knows."""
    return max(local_latest, hub_floor) + 1


def resolved_retries_max(override: int | None, node_retries_max: int | None, default: int) -> int:
    """An explicit override (the zero-budget escalation mints), else the node's own, else the default."""
    if override is not None:
        return override
    return node_retries_max if node_retries_max is not None else default


def escalation_mint_admitted(open_escalation: ParkedEscalation | None) -> bool:
    """An escalation mint is refused while the chunk already has an open escalation."""
    return open_escalation is None


class CarriedOwnerMove(StrEnum):
    """What a fresh mint does with the owner it carries from a prior lease."""

    SELECT = "select"
    KEEP = "keep"
    REFUSE = "refuse"


def carried_owner_move(carried_owner: str | None, acceptable: Sequence[str]) -> CarriedOwnerMove:
    """A fresh mint that carries its prior lease's owner — a retry, or a recovery spawn — keeps it
    only while the deciding envelope's acceptable set still admits it (an empty set admits any
    owner), else refuses it; with no carried owner the mint selects as an ordinary one does."""
    if carried_owner is None:
        return CarriedOwnerMove.SELECT
    if not acceptable or carried_owner in acceptable:
        return CarriedOwnerMove.KEEP
    return CarriedOwnerMove.REFUSE


# --------------------------------------------------------------------------------------------- #
# Failing, escalating, and preempting an attempt.
# --------------------------------------------------------------------------------------------- #


class FailureMove(StrEnum):
    ABANDON = "abandon"
    RETRY = "retry"
    DEFER = "defer"
    ESCALATE_OWNER_UNRESOLVABLE = "escalate-owner-unresolvable"
    ESCALATE_EXHAUSTED = "escalate-exhausted"


def failure_move(*, retried: int, retries_max: int, owner_blocked: bool, detached: bool, braked: bool) -> FailureMove:
    """A failed attempt on a chunk routed elsewhere (or gone) is abandoned before anything else —
    a retry would mint into a chunk this runner no longer holds. Then a retry while budget is left
    and the owner resolves; then a deferral under the local brake; then an escalation, for the
    unresolvable owner first."""
    if detached:
        return FailureMove.ABANDON
    if retried < retries_max and not owner_blocked:
        return FailureMove.RETRY
    if braked and brake_defers(LeaseMove.ESCALATE):
        return FailureMove.DEFER
    if owner_blocked:
        return FailureMove.ESCALATE_OWNER_UNRESOLVABLE
    return FailureMove.ESCALATE_EXHAUSTED


class InPlaceEscalationMove(StrEnum):
    ABANDON = "abandon"
    DEFER = "defer"
    ESCALATE = "escalate"


def in_place_escalation_move(*, detached: bool, braked: bool) -> InPlaceEscalationMove:
    """The same detached-then-braked precedence :func:`failure_move` takes ahead of its escalation, shared by every
    escalation an attempt takes in place of a launch: an unresolvable owner, and a launch a changed harness version
    refused."""
    if detached:
        return InPlaceEscalationMove.ABANDON
    if braked and brake_defers(LeaseMove.ESCALATE):
        return InPlaceEscalationMove.DEFER
    return InPlaceEscalationMove.ESCALATE


@domain_model
@dataclass(frozen=True)
class OwnerUnresolvableClosure:
    """How an owner-unresolvable escalation closes its lease."""

    #: ``unavailable`` for a known but unavailable owner, else ``unknown``.
    owner_status: str
    #: The store-only mint reason for a never-spawned escalation mint, else ``None`` (plain ``escalated``).
    closure_reason: str | None


def owner_unresolvable_closure(lease: Lease, *, unavailable: bool) -> OwnerUnresolvableClosure:
    """A lease that never spawned is the escalation mint itself and closes under its own reason."""
    return OwnerUnresolvableClosure(
        owner_status="unavailable" if unavailable else "unknown",
        closure_reason=ESCALATION_MINT if lease.session is None else None,
    )


# --------------------------------------------------------------------------------------------- #
# Dormant sessions: restart-resume, unpause, answers.
# --------------------------------------------------------------------------------------------- #


class RestartDisposition(StrEnum):
    PARK = "park"
    PREEMPT = "preempt"
    RESTART = "restart"
    ABANDON = "abandon"
    #: The chunk's status is one this build cannot read: the restart mark stays for the next tick.
    HOLD = "hold"


def restart_disposition(view: ChunkState, runner_id: str, *, fenced: bool) -> RestartDisposition:
    """A restart-marked lease on a chunk still routed here parks under a pause (the pause outranks a
    move), is preempted when a restart fenced it out while the runner was down, and otherwise
    resumes in place while the chunk runs. A status this build cannot read holds the mark rather than
    abandon a chunk that may still run. Anything else — routed away, ended — is abandoned."""
    ours = not routed_away(view, runner_id)
    if ours and view.pause is not None:
        return RestartDisposition.PARK
    if ours and fenced:
        return RestartDisposition.PREEMPT
    if ours and isinstance(view.status, Unrecognized):
        return RestartDisposition.HOLD
    if ours and view.status == ChunkStatus.RUNNING:
        return RestartDisposition.RESTART
    return RestartDisposition.ABANDON


def pause_park_drain_expired(park: PausePark, *, now: datetime, drain_seconds: float) -> bool:
    """The interrupt's budget has run out: a survivor of the park's interrupt is SIGKILLed."""
    return now >= park.parked_at + timedelta(seconds=drain_seconds)


def park_names_elicitation(park: PausePark, elicitation: PendingElicitation | None) -> bool:
    """The park's interrupt signalled this standing elicitation — settling must wait on it too. An
    unnamed standing record is a usage-limit judge park's, left for its relaunch."""
    return (
        park.interrupted_elicitation_id is not None
        and elicitation is not None
        and elicitation.id == park.interrupted_elicitation_id
    )


class UnpauseMove(StrEnum):
    #: Still paused, braked, or routed away — wait (Pull's lease reconcile owns a detach).
    WAIT = "wait"
    #: The lease is also ask-parked: clear the pause park; an answer restarts it.
    CLEAR_AWAIT_ANSWER = "clear-await-answer"
    #: A usage-limit judge park stands: relaunch the judge.
    RELAUNCH_JUDGE = "relaunch-judge"
    #: No warm environment or session to resume into.
    CANNOT_RESUME = "cannot-resume"
    #: Wake the dormant session.
    WAKE = "wake"


def unpause_move(
    view: ChunkState,
    runner_id: str,
    *,
    braked: bool,
    ask_parked: bool,
    judge_parked: bool,
    has_env_and_session: bool,
) -> UnpauseMove:
    """Once a pause park has settled: a lifted pause on a chunk still routed here wakes the
    session — unless a question underneath it or a standing judge park claims the resume instead.
    A braking runner starts nothing and outranks every answer below, the ask-parked clear
    included: the pause-park stands until the brake lifts."""
    if braked or view.pause is not None or routed_away(view, runner_id):
        return UnpauseMove.WAIT
    if ask_parked:
        return UnpauseMove.CLEAR_AWAIT_ANSWER
    if judge_parked:
        return UnpauseMove.RELAUNCH_JUDGE
    if not has_env_and_session:
        return UnpauseMove.CANNOT_RESUME
    return UnpauseMove.WAKE


def answer_ready(question: HubQuestion) -> bool:
    """A parked session wakes only on an answered question that carries its answer."""
    return question.answered and question.answer is not None


# --------------------------------------------------------------------------------------------- #
# Held chunks: applying the hub's answer, and driving a chunk with no active lease.
# --------------------------------------------------------------------------------------------- #


def chunk_paused(view: ChunkState) -> bool:
    """A per-chunk pause stands — the fact, or the status it derives."""
    return view.pause is not None or view.status == ChunkStatus.PAUSED


class SpawnHold(StrEnum):
    PAUSED = "paused"
    STATUS_UNRECOGNIZED = "status-unrecognized"


def spawn_hold(view: ChunkState) -> SpawnHold | None:
    """What holds a spawn into this chunk: its pause, else an unreadable status."""
    if chunk_paused(view):
        return SpawnHold.PAUSED
    if isinstance(view.status, Unrecognized):
        return SpawnHold.STATUS_UNRECOGNIZED
    return None


class ApplyMove(StrEnum):
    ENTER_NEXT = "enter-next"
    #: The next node waits out a per-chunk pause — the binding is held, nothing spawns.
    HOLD_PAUSED = "hold-paused"
    #: The next node waits on a chunk status this build cannot read — the binding is held, nothing spawns.
    HOLD_STATUS_UNRECOGNIZED = "hold-status-unrecognized"
    HOLD_FOR_HUB_NODE = "hold-for-hub-node"
    RELEASE_MIGRATED = "release-migrated"
    RELEASE_DONE = "release-done"
    HOLD_AT_GATE = "hold-at-gate"
    NONE = "none"


def apply_move(
    outcome: ApplyOutcome | Unrecognized,
    next_envelope: Envelope | None,
    *,
    hold: SpawnHold | None,
) -> ApplyMove:
    """What the hub's answer to an applied step means here. A ``hold`` holds the binding and spawns no
    worker until it clears; an unreadable outcome moves nothing — the held-chunk pass reads the hub."""
    if isinstance(outcome, Unrecognized):
        return ApplyMove.NONE
    if outcome == ApplyOutcome.NEXT and next_envelope is not None:
        if hold is SpawnHold.PAUSED:
            return ApplyMove.HOLD_PAUSED
        if hold is SpawnHold.STATUS_UNRECOGNIZED:
            return ApplyMove.HOLD_STATUS_UNRECOGNIZED
        return ApplyMove.ENTER_NEXT
    if outcome == ApplyOutcome.HUB_NODE_TAKEN:
        return ApplyMove.HOLD_FOR_HUB_NODE
    if outcome == ApplyOutcome.MIGRATED:
        return ApplyMove.RELEASE_MIGRATED
    if outcome == ApplyOutcome.DONE:
        return ApplyMove.RELEASE_DONE
    if outcome == ApplyOutcome.PARKED_AT_GATE:
        return ApplyMove.HOLD_AT_GATE
    return ApplyMove.NONE


class HeldChunkMove(StrEnum):
    RELEASE_DONE = "release-done"
    RELEASE_STOPPED = "release-stopped"
    #: A gate park whose route left this runner — nothing left here to resolve.
    RELEASE_DETACHED_GATE = "release-detached-gate"
    RESOLVE_GATE = "resolve-gate"
    SPAWN_ADVANCED = "spawn-advanced"
    POLL_HUB_NODE = "poll-hub-node"
    HOLD = "hold"


#: The held-chunk moves an open takeover suppresses: those that would start a session or move the chunk on.
TAKEOVER_SUPPRESSED_HELD_MOVES: frozenset[HeldChunkMove] = frozenset(
    {HeldChunkMove.RESOLVE_GATE, HeldChunkMove.SPAWN_ADVANCED}
)


def held_chunk_reads_local_epoch(view: ChunkState) -> bool:
    """The one held-chunk arm that compares against this runner's own latest epoch: a running
    chunk the hub reports an epoch for."""
    return view.status == ChunkStatus.RUNNING and view.latest_epoch is not None


def held_chunk_move(
    view: ChunkState,
    *,
    runner_id: str,
    local_latest_epoch: int,
    lease_in_binding_tenure: bool,
    taken_over: bool,
) -> HeldChunkMove:
    """A held chunk with no active lease: an ended chunk releases; a decided gate whose route left
    this runner releases, one still here resolves; a running chunk at a strictly newer hub epoch
    enters its node only when FILL does not own that entry (a just-escalated one stays at the
    SAME epoch until its fact flushes); a chunk at a hub node is stepped. Non-releasing moves
    hold the environments until a terminal outcome.
    ``taken_over`` holds only moves that start a session or advance the chunk."""
    move = _held_chunk_move(
        view,
        runner_id=runner_id,
        local_latest_epoch=local_latest_epoch,
        lease_in_binding_tenure=lease_in_binding_tenure,
    )
    if taken_over and move in TAKEOVER_SUPPRESSED_HELD_MOVES:
        return HeldChunkMove.HOLD
    return move


def _held_chunk_move(
    view: ChunkState,
    *,
    runner_id: str,
    local_latest_epoch: int,
    lease_in_binding_tenure: bool,
) -> HeldChunkMove:
    if view.status == ChunkStatus.DONE:
        return HeldChunkMove.RELEASE_DONE
    if view.status == ChunkStatus.STOPPED:
        return HeldChunkMove.RELEASE_STOPPED
    decision = view.decision
    if decision is not None and routed_away(view, runner_id):
        return HeldChunkMove.RELEASE_DETACHED_GATE
    if decision is not None and decision.resolved_choice is not None and not decision.transitioned:
        return HeldChunkMove.RESOLVE_GATE
    hub_epoch = view.latest_epoch
    if (
        view.status == ChunkStatus.RUNNING
        and hub_epoch is not None
        and hub_epoch > local_latest_epoch
        and not owns_node_entry(
            view,
            local_epoch=local_latest_epoch,
            open_escalation_epoch=None,
            lease_in_binding_tenure=lease_in_binding_tenure,
        )
    ):
        return HeldChunkMove.SPAWN_ADVANCED
    if view.status == ChunkStatus.DELIVERING:
        return HeldChunkMove.POLL_HUB_NODE
    return HeldChunkMove.HOLD


def gate_resolution_epoch(hub_epoch: int | None, decision: ChunkGate) -> int:
    """The epoch the resolving submission is fenced at: the chunk's current epoch. A decision
    belongs to the visit that opened it, and a claim reserved after a route-releasing landing
    sits at a later epoch than the decision — the decision id, not its epoch, carries the visit."""
    return max(hub_epoch, decision.epoch) if hub_epoch is not None else decision.epoch


def gate_resolution_lease_id(parked: Lease | None, epoch: int) -> str | None:
    """The resolving submission names the parked lease only when it sits at the submission epoch."""
    return parked.lease_id if parked is not None and parked.epoch == epoch else None


# --------------------------------------------------------------------------------------------- #
# The outbound drain: what a flushed completion or decision does to its lease.
# --------------------------------------------------------------------------------------------- #


class CompletionMove(StrEnum):
    FAIL = "fail"
    #: Close escalated under the spend cap — the next attempt is not spawned, no retry is spent.
    ESCALATE_SPEND_CAP = "escalate-spend-cap"
    CLOSE_AND_APPLY = "close-and-apply"


def completion_move(outcome: ApplyOutcome | Unrecognized, *, capped: bool) -> CompletionMove:
    """A rejected completion fails the attempt. A completion that advanced the chunk while its
    spend reached the cap closes the lease escalated — so the escalation reads open here, like any
    other — instead of entering the next node. An outcome this build cannot read may have advanced
    the chunk, so the cap holds it the same way; uncapped, it closes and applies like anything else."""
    if isinstance(outcome, Unrecognized):
        return CompletionMove.ESCALATE_SPEND_CAP if capped else CompletionMove.CLOSE_AND_APPLY
    if outcome == ApplyOutcome.FAILURE:
        return CompletionMove.FAIL
    if outcome == ApplyOutcome.NEXT and capped:
        return CompletionMove.ESCALATE_SPEND_CAP
    return CompletionMove.CLOSE_AND_APPLY


@domain_model
@dataclass(frozen=True)
class CompletionClosure:
    """The closure a closing completion move writes: its reason, and the escalation cause recorded beside it."""

    reason: LeaseChangeCause
    escalation_cause: EscalationCause | None = None


#: Spend-cap closes escalated under its own cause (open locally); an applied completion closes transitioned.
COMPLETION_CLOSURES: Mapping[CompletionMove, CompletionClosure] = MappingProxyType(
    {
        CompletionMove.ESCALATE_SPEND_CAP: CompletionClosure(LeaseClosureReason.ESCALATED, EscalationCause.SPEND_CAP),
        CompletionMove.CLOSE_AND_APPLY: CompletionClosure(LeaseClosureReason.TRANSITIONED),
    }
)


class DecisionMove(StrEnum):
    FAIL = "fail"
    CLOSE_PARKED = "close-parked"


def decision_move(outcome: ApplyOutcome | Unrecognized) -> DecisionMove:
    """A rejected gate decision fails the attempt; an applied one parks the chunk on the decision, as
    does an outcome this build cannot read — the hub consumed the decision and did not refuse it."""
    if isinstance(outcome, Unrecognized):
        return DecisionMove.CLOSE_PARKED
    return DecisionMove.FAIL if outcome == ApplyOutcome.FAILURE else DecisionMove.CLOSE_PARKED


def spend_cap_reached(cost: ChunkSpend, cap: float | None) -> bool:
    """The chunk's hub-derived spend — billed plus estimated, the one figure — has reached the
    per-chunk cap. A row carrying neither amount contributes $0, so the figure is a lower bound
    and the cap trips no later than true spend."""
    return cap is not None and cost.figure.amount() >= cap


def spend_cap_detail(cost: ChunkSpend, cap: float) -> str:
    """The spend-cap escalation's detail line, its spend rendered as the one figure."""
    return f"spend cap ${cap:.2f} reached (spend {cost.figure.rendered()})"


# --------------------------------------------------------------------------------------------- #
# Loop steps: REAP, restart-resume marking, PULL's lease reconcile, ADVANCE, FILL.
# --------------------------------------------------------------------------------------------- #


class ReapMove(StrEnum):
    #: A takeover holds it, it is parked, or its submission is pending — not REAP's to expire.
    SKIP = "skip"
    SHELL_RECOVERY = "shell-recovery"
    REAP_UNSPAWNED = "reap-unspawned"
    #: Exited — ADVANCE's (exit is the done declaration).
    LEAVE_EXITED = "leave-exited"
    #: Stalled or past its time limit, but the local brake holds the kill.
    DEFER = "defer"
    REAP_OVER_LIMIT = "reap-over-limit"
    REAP_STALLED = "reap-stalled"
    RUN_ON = "run-on"


def reap_move(
    lease: Lease,
    *,
    taken_over: bool,
    parked: bool,
    alive: bool,
    stale: bool,
    braked: bool,
    over_limit: bool = False,
    shell_phase: str | None = None,
    pending_submission: bool = False,
) -> ReapMove:
    """An unspawned lease is reaped even under the brake — crash residue with no live work. A
    stalled live worker, or one past its time limit, is reaped unless the brake holds the kill; a pause is
    not a drain. A worker both over its limit and stalled is reaped for the limit."""
    if taken_over or parked or pending_submission:
        return ReapMove.SKIP
    if shell_phase is not None:
        return ReapMove.SHELL_RECOVERY if shell_phase == "running" else ReapMove.SKIP
    if not spawned(lease):
        return ReapMove.DEFER if braked and brake_defers(LeaseMove.REAP_UNSPAWNED) else ReapMove.REAP_UNSPAWNED
    if not alive:
        return ReapMove.LEAVE_EXITED
    if over_limit:
        return ReapMove.DEFER if braked and brake_defers(LeaseMove.REAP_OVER_LIMIT) else ReapMove.REAP_OVER_LIMIT
    if not stale:
        return ReapMove.RUN_ON
    return ReapMove.DEFER if braked and brake_defers(LeaseMove.REAP_STALLED) else ReapMove.REAP_STALLED


def resumable(
    lease: Lease,
    *,
    parked: Container[str],
    pending_submission: Container[str],
    eliciting: Container[str],
    backing_off: Container[str],
    taken_over: bool,
) -> bool:
    """Whether a restart marks the lease for same-lease resume: spawned, and neither held by a
    takeover, parked, mid-submission, mid-elicitation, nor backing off — each would wake a second
    process on the session, or skip a wait already durable. A mid-elicitation lease re-minted
    instead would leave the stale elicitation record to be misread as the resumed generation's
    own verdict."""
    if not spawned(lease) or taken_over:
        return False
    lease_id = lease.lease_id
    return not (
        lease_id in parked or lease_id in pending_submission or lease_id in eliciting or lease_id in backing_off
    )


def crash_orphaned(lease: Lease, *, session_ended: bool, alive: bool, stale: bool) -> bool:
    """Of the resumable leases, a crash orphaned those whose session neither declared itself done,
    nor survived the crash, nor had already gone stale before it. A stale one is judged as a dead
    session instead, consuming a retry only if no verdict comes."""
    return not session_ended and not alive and not stale


def reconcilable(lease: Lease, *, session_ended: bool, alive: bool, taken_over: bool) -> bool:
    """Whether the daemon's start stops ``lease``'s session through its harness: a session whose current generation
    is unfinished — it never declared itself done — with no live worker or judge on it, and no person holding it. Its
    driver may have died with the daemon and left the turn running."""
    return lease.session is not None and not session_ended and not alive and not taken_over


class LeaseReconcileMove(StrEnum):
    ABANDON = "abandon"
    PARK = "park"
    PREEMPT = "preempt"
    NONE = "none"


def lease_reconcile_move(
    view: ChunkState, lease: Lease, *, runner_id: str, pause_parked: Container[str], fenced: bool
) -> LeaseReconcileMove:
    """A stopped or routed-away chunk abandons its lease — under a forced takeover too: a detach
    gives the environments back, person or not. A pause parks a spawned lease once (it outranks a
    move); an unspawned one has no worker to park and is left to Reap's orphan arm. A fence-out
    preempts."""
    if view.status == ChunkStatus.STOPPED or routed_away(view, runner_id):
        return LeaseReconcileMove.ABANDON
    if view.pause is not None:
        state: LeaseState = "running" if spawned(lease) else "spawning"
        if lease_move_legal(state, LeaseMove.PARK_PAUSED) and needs_pause_park(lease.lease_id, pause_parked):
            return LeaseReconcileMove.PARK
        return LeaseReconcileMove.NONE
    if fenced:
        return LeaseReconcileMove.PREEMPT
    return LeaseReconcileMove.NONE


class AdvanceMove(StrEnum):
    SKIP_RECOVERING = "skip-recovering"
    HOLD_MISMATCH = "hold-mismatch"
    PARK_MISMATCHED_ASK = "park-mismatched-ask"
    SKIP_TAKEN_OVER = "skip-taken-over"
    SKIP_UNSPAWNED = "skip-unspawned"
    SKIP_RESUME_MARKED = "skip-resume-marked"
    SKIP_PENDING_SUBMISSION = "skip-pending-submission"
    ON_UNPAUSE = "on-unpause"
    ON_ANSWER = "on-answer"
    ON_OVERLOAD_BACKOFF = "on-overload-backoff"
    RUNNING = "running"
    EXITED = "exited"


def advance_move(
    lease: Lease,
    *,
    taken_over: bool,
    resume_marked: bool,
    pending_submission: bool,
    pause_parked: bool,
    ask_parked: bool,
    backing_off: bool,
    alive: bool,
    recovering: bool = False,
    mismatched: bool = False,
    dormant: bool = False,
    unforwarded_ask: bool = False,
) -> AdvanceMove:
    """ADVANCE's per-lease dispatch, in precedence order. A pause park is finished before an ask
    park is polled, and both before an overload backoff — an operator's resume is an explicit go
    that skips the rest of the wait. A backing-off lease is checked before liveness, since its
    worker has already exited."""
    if recovering:
        return AdvanceMove.SKIP_RECOVERING
    if mismatched:
        if (
            unforwarded_ask
            and lease.pid is not None
            and lease.process_start_time is not None
            and lease.pgid is not None
            and dormant
        ):
            return AdvanceMove.PARK_MISMATCHED_ASK
        return AdvanceMove.HOLD_MISMATCH
    if taken_over:
        return AdvanceMove.SKIP_TAKEN_OVER
    if not spawned(lease):
        return AdvanceMove.SKIP_UNSPAWNED
    if resume_marked:
        return AdvanceMove.SKIP_RESUME_MARKED
    if pending_submission:
        return AdvanceMove.SKIP_PENDING_SUBMISSION
    if pause_parked:
        return AdvanceMove.ON_UNPAUSE
    if ask_parked:
        return AdvanceMove.ON_ANSWER
    if backing_off:
        return AdvanceMove.ON_OVERLOAD_BACKOFF
    return AdvanceMove.RUNNING if alive else AdvanceMove.EXITED


@domain_model
@dataclass(frozen=True)
class AwaitElicitation:
    """First stage: a live elicitation under the staleness bound is awaited."""


@domain_model
@dataclass(frozen=True)
class CollectElicitation[E]:
    """First stage: the launched verdict ``elicitation`` is collected."""

    elicitation: E


@domain_model
@dataclass(frozen=True)
class Classify:
    """First stage: no elicitation is in flight, so the exit is classified."""


@domain_model
@dataclass(frozen=True)
class ParkOnUsageLimit[L]:
    """Second stage: park the lease on the usage ``limit`` its exit reported."""

    limit: L


@domain_model
@dataclass(frozen=True)
class RecordOverload[O]:
    """Second stage: record the provider ``overload`` its exit reported."""

    overload: O


@domain_model
@dataclass(frozen=True)
class CloseOverloadStreak:
    """Second stage: a clean exit, which closes any open overload streak."""


@domain_model
@dataclass(frozen=True)
class BackOff:
    """Third stage: the lease backs off in place."""


@domain_model
@dataclass(frozen=True)
class ParkOnAsk[A]:
    """Third stage: park the lease on the unforwarded ``ask`` its exit holds."""

    ask: A


@domain_model
@dataclass(frozen=True)
class Judge:
    """Third stage: nothing else claims the exit, so it is judged."""


type ElicitationMove[E] = AwaitElicitation | CollectElicitation[E] | Classify
type ClassifiedMove[L, O] = ParkOnUsageLimit[L] | RecordOverload[O] | CloseOverloadStreak
type SettledMove[A] = BackOff | ParkOnAsk[A] | Judge


def exited_worker_elicitation_move[E](*, elicitation: E | None, still_pending: bool) -> ElicitationMove[E]:
    """First stage: a launched verdict elicitation is collected, never re-judged, and never pre-empted
    by an ask the worker raised before it exited. A live one under the staleness bound is awaited."""
    if elicitation is None:
        return Classify()
    return AwaitElicitation() if still_pending else CollectElicitation(elicitation)


def exited_worker_classified_move[L, O](*, limit: L | None, overload: O | None) -> ClassifiedMove[L, O]:
    """Second stage, over the one exit's classification: a usage limit outranks provider overload (the
    two are mutually exclusive reasons), and a clean exit closes any open overload streak. An overload's
    write decides the third stage, so it is named here, not decided."""
    if limit is not None:
        return ParkOnUsageLimit(limit)
    return RecordOverload(overload) if overload is not None else CloseOverloadStreak()


def exited_worker_settled_move[A](*, backing_off: bool, ask: A | None) -> SettledMove[A]:
    """Third stage, once the overload write (if any) is known: a lease backing off in place waits, an
    exit holding an unforwarded ask parks on it, and anything else is judged."""
    if backing_off:
        return BackOff()
    return ParkOnAsk(ask) if ask is not None else Judge()


@domain_model
@dataclass(frozen=True)
class SlotBinding:
    """A binding as its slots are counted: its workspace, and the project it resolved to (``None`` while unresolved)."""

    workspace_id: str
    project_id: str | None


def _hold_counts_against(hold: OpenLeaseHold, binding: SlotBinding) -> bool:
    """Whether one held row counts against ``binding``: a row naming a project counts against that project's
    binding, one whose project is not known against every binding on its workspace, and one naming no workspace — or
    a lease holding no binding at all — against every binding, so an unknown row can only make a binding claim less."""
    if not hold.held or hold.workspace_id is None:
        return True
    if hold.project_id is None:
        return hold.workspace_id == binding.workspace_id
    return hold.project_id == binding.project_id


def binding_usage(bindings: Sequence[SlotBinding], holds: Iterable[OpenLeaseHold]) -> tuple[int, ...]:
    """How many open leases count against each of ``bindings``, in order — each open lease once per chunk, however
    many environments it holds."""
    by_chunk: dict[str, list[OpenLeaseHold]] = {}
    for hold in holds:
        by_chunk.setdefault(hold.chunk_id, []).append(hold)
    return tuple(
        sum(1 for rows in by_chunk.values() if any(_hold_counts_against(row, binding) for row in rows))
        for binding in bindings
    )


def open_lease_count(holds: Iterable[OpenLeaseHold]) -> int:
    """How many open leases the runner holds — one per chunk."""
    return len({hold.chunk_id for hold in holds})


def free_slots(agents: int, used: int) -> int:
    """How many new claims a binding of ``agents`` may make with ``used`` open; never below zero."""
    return max(agents - used, 0)
