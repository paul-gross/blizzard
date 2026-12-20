"""Lifecycle's decisions, pinned by value — plain leases, chunk views and queue entries, no store,
no hub, no clock (``winter_fleet.runner.lifecycle.model``)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import get_args

import pytest

from tests.support.runner_fakes import make_envelope
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.leases import LeaseClosureReason, LeaseState
from winter_fleet.foundation.node_steps import ApplyOutcome, SessionMode
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.harness.registry import UnavailableHarnessError
from winter_fleet.runner.hub.client import (
    ClaimConflict,
    ClaimedRoute,
    DependencyDenial,
    HubQuestion,
    IncompatibleDenial,
    PausedDenial,
    QueueBlock,
    QueueEntry,
    RouteClaimOutcome,
    TerminalDenial,
)
from winter_fleet.runner.leases.closure import ESCALATION_MINT, cause_of
from winter_fleet.runner.leases.elicitation import PendingElicitation
from winter_fleet.runner.leases.escalations import ParkedEscalation
from winter_fleet.runner.leases.model import Lease
from winter_fleet.runner.lifecycle.model import (
    COMPLETION_CLOSURES,
    LEASE_MOVES,
    AdvanceMove,
    ApplyMove,
    AwaitElicitation,
    BackOff,
    CarriedOwnerMove,
    ClaimVerdict,
    Classify,
    CloseOverloadStreak,
    CollectElicitation,
    CompletionClosure,
    CompletionMove,
    DecisionMove,
    FailureMove,
    Fenced,
    HeldChunkMove,
    InPlaceEscalationMove,
    InterruptedClaimMove,
    Judge,
    LeaseMove,
    LeaseReconcileMove,
    MintOwnerSource,
    ParkOnAsk,
    ParkOnUsageLimit,
    ReapMove,
    RecordOverload,
    RestartDisposition,
    SpawnHold,
    TakeoverHolds,
    UnpauseMove,
    adopt_enters_node,
    advance_move,
    answer_ready,
    apply_move,
    brake_defers,
    carried_owner_move,
    claim_disposition,
    claim_verdict,
    completion_move,
    crash_orphaned,
    decision_move,
    escalation_mint_admitted,
    exited_worker_classified_move,
    exited_worker_elicitation_move,
    exited_worker_settled_move,
    failure_move,
    free_slots,
    gate_resolution_epoch,
    gate_resolution_lease_id,
    held_chunk_move,
    held_chunk_reads_local_epoch,
    in_place_escalation_move,
    interrupted_claim_move,
    lease_move_legal,
    lease_reconcile_move,
    mint_owner_source,
    next_lease_epoch,
    owner_unresolvable_closure,
    owns_node_entry,
    park_names_elicitation,
    pause_park_drain_expired,
    pick_claim_entry,
    reap_move,
    reclaim_verdict,
    recovery_owner,
    resolved_retries_max,
    restart_disposition,
    resumable,
    routed_away,
    spend_cap_detail,
    spend_cap_reached,
    unpause_move,
)
from winter_fleet.runner.lifecycle.session import (
    ResumedSession,
    ResumeTarget,
    member_skip_reason,
    model_breach_reason,
    model_drifted,
    resume_target,
    rotation_breach,
    selection_is_strict,
)
from winter_fleet.runner.lifecycle.takeover import OpenTakeover
from winter_fleet.runner.node_steps.chunk_state import ChunkGate, ChunkPause, ChunkSpend, ChunkState
from winter_fleet.runner.node_steps.envelope import EnvelopeNode, RotateBounds
from winter_fleet.runner.throttle.pause import PausePark

_NOW = datetime(2026, 10, 4, 12, 0, tzinfo=UTC)
_ME = "r1"
_PAUSE = ChunkPause(by="operator", set_at="2026-10-04T12:00:00Z")


def _lease(*, lease_id: str = "lease_1", epoch: int = 1, spawned: bool = True, harness_id: str | None = "cc") -> Lease:
    return Lease(
        lease_id=lease_id,
        chunk_id="ch_1",
        graph_id="g_1",
        node_id="nd_build",
        node_name="build",
        epoch=epoch,
        retries_max=2,
        created_at=_NOW,
        pid=100 if spawned else None,
        process_start_time="start-100" if spawned else None,
        session_id="sess-a" if spawned else None,
        harness_id=harness_id,
    )


def _view(
    status: ChunkStatus = ChunkStatus.RUNNING,
    *,
    route: str | None = _ME,
    epoch: int | None = 1,
    pause: ChunkPause | None = None,
    restart_epochs: list[int] | None = None,
    decision: ChunkGate | None = None,
) -> ChunkState:
    return ChunkState(
        chunk_id="ch_1",
        status=status,
        route_runner_id=route,
        latest_epoch=epoch,
        pause=pause,
        restart_epochs=restart_epochs or [],
        decision=decision,
    )


def _takeover(*, reference_epoch: int | None = 1, fence_epoch: int | None = None) -> OpenTakeover:
    return OpenTakeover(
        takeover_id="tko_1",
        chunk_id="ch_1",
        lease_id="lease_1",
        session_id="sess-a",
        workdir="/ws/e1",
        fence_epoch=fence_epoch,
        opened_at=_NOW,
        harness_id="cc",
        reference_epoch=reference_epoch,
    )


def _entry(chunk_id: str, *, blocked: bool = False) -> QueueEntry:
    return QueueEntry(
        chunk_id=chunk_id,
        graph_id="g_1",
        position=0,
        blocked=QueueBlock(prerequisite_chunk_id="ch_pre") if blocked else None,
    )


def _won() -> RouteClaimOutcome:
    return RouteClaimOutcome(
        claimed=ClaimedRoute(
            chunk_id="ch_1",
            runner_id=_ME,
            workspace_id="ws",
            environment_ids=["e1"],
            route_token="tok",
            envelope=make_envelope("ch_1", "build", node_id="nd_build", choices=[("pass", "ok")]),
        )
    )


_OUTCOMES = {
    ClaimVerdict.WON: _won(),
    ClaimVerdict.PAUSED: RouteClaimOutcome(denied_paused=PausedDenial(chunk_id="ch_1", runner_id=_ME)),
    ClaimVerdict.NOT_CLAIMABLE: RouteClaimOutcome(denied_terminal=TerminalDenial(chunk_id="ch_1", status="not_ready")),
    ClaimVerdict.DEPENDENCY: RouteClaimOutcome(
        denied_dependency=DependencyDenial(chunk_id="ch_1", prerequisite_chunk_id="ch_pre")
    ),
    ClaimVerdict.INCOMPATIBLE: RouteClaimOutcome(
        denied_incompatible=IncompatibleDenial(chunk_id="ch_1", incompatible_runner_id=_ME)
    ),
    ClaimVerdict.LOST: RouteClaimOutcome(conflict=ClaimConflict(chunk_id="ch_1", held_by_runner_id="r2")),
}


# --- lease moves ------------------------------------------------------------------------------ #


def test_lease_moves_declare_only_the_pause_park_the_code_enforces() -> None:
    """A pause parks every spawned lease, an ask-parked one included; an unspawned or closed
    lease has no worker to park. No other move is claimed by the table."""
    assert {state: set(moves) for state, moves in LEASE_MOVES.items()} == {
        "spawning": set(),
        "running": {LeaseMove.PARK_PAUSED},
        "stale": {LeaseMove.PARK_PAUSED},
        "exited": {LeaseMove.PARK_PAUSED},
        "parked": {LeaseMove.PARK_PAUSED},
        "backing-off": {LeaseMove.PARK_PAUSED},
        "closed": set(),
    }
    assert set(LEASE_MOVES) == set(get_args(LeaseState))
    assert lease_move_legal("parked", LeaseMove.PARK_PAUSED)
    assert not lease_move_legal("spawning", LeaseMove.PARK_PAUSED)


def test_preempt_kills_under_brake() -> None:
    assert not brake_defers(LeaseMove.PREEMPT)
    assert brake_defers(LeaseMove.START_PROCESS)  # the re-entry spawn is what waits
    assert not brake_defers(LeaseMove.ABANDON)
    assert not brake_defers(LeaseMove.PARK_PAUSED)


# --- claiming --------------------------------------------------------------------------------- #


def test_pick_claim_entry_strict_vs_pass_over() -> None:
    entries = [_entry("ch_a", blocked=True), _entry("ch_b"), _entry("ch_c")]
    assert pick_claim_entry(entries, strict=True) is None
    picked = pick_claim_entry(entries, strict=False)
    assert picked is not None and picked.chunk_id == "ch_b"
    assert pick_claim_entry([], strict=False) is None
    head = pick_claim_entry([_entry("ch_b")], strict=True)
    assert head is not None and head.chunk_id == "ch_b"


@pytest.mark.parametrize(
    ("verdict", "strict", "drop", "release", "keep_filling"),
    [
        (ClaimVerdict.WON, False, True, False, True),
        (ClaimVerdict.PAUSED, False, True, True, False),
        (ClaimVerdict.NOT_CLAIMABLE, False, True, True, True),
        (ClaimVerdict.DEPENDENCY, False, True, True, True),
        (ClaimVerdict.DEPENDENCY, True, False, True, False),
        (ClaimVerdict.INCOMPATIBLE, True, True, True, True),
        (ClaimVerdict.LOST, True, True, True, True),
    ],
)
def test_claim_disposition_per_outcome(
    verdict: ClaimVerdict, strict: bool, drop: bool, release: bool, keep_filling: bool
) -> None:
    assert claim_verdict(_OUTCOMES[verdict]) is verdict
    disposition = claim_disposition(verdict, strict=strict)
    assert (disposition.drop_entry, disposition.release, disposition.keep_filling) == (drop, release, keep_filling)


def test_reclaim_collapses_denials_to_release() -> None:
    assert reclaim_verdict(_OUTCOMES[ClaimVerdict.WON]) is ClaimVerdict.WON
    assert reclaim_verdict(_OUTCOMES[ClaimVerdict.PAUSED]) is ClaimVerdict.PAUSED
    for verdict in (ClaimVerdict.NOT_CLAIMABLE, ClaimVerdict.DEPENDENCY, ClaimVerdict.INCOMPATIBLE, ClaimVerdict.LOST):
        assert reclaim_verdict(_OUTCOMES[verdict]) is ClaimVerdict.LOST


def test_interrupted_claim_move_table() -> None:
    def move(view: ChunkState, *, requeued: bool = False, braked: bool = False) -> InterruptedClaimMove:
        return interrupted_claim_move(view, runner_id=_ME, requeued=requeued, braked=braked)

    assert move(_view(), requeued=True) is InterruptedClaimMove.RESUME_REQUEUED
    assert move(_view(route="r2"), requeued=True) is InterruptedClaimMove.RELEASE_REQUEUED_ELSEWHERE
    decided = ChunkGate(decision_id="dc_1", node_id="nd_gate", epoch=1)
    assert move(_view(decision=decided)) is InterruptedClaimMove.HOLD
    assert move(_view()) is InterruptedClaimMove.ADOPT  # FILL's when it owns the node entry
    assert move(_view(ChunkStatus.READY, route=None)) is InterruptedClaimMove.RECLAIM
    assert move(_view(ChunkStatus.READY, route=None), braked=True) is InterruptedClaimMove.HOLD
    assert move(_view(route="r2")) is InterruptedClaimMove.RELEASE_OTHER_RUNNER
    assert move(_view(ChunkStatus.NEEDS_HUMAN, route=None)) is InterruptedClaimMove.RELEASE_NO_ROUTE
    assert move(_view(ChunkStatus.NEEDS_HUMAN)) is InterruptedClaimMove.HOLD


def test_open_holding_takeover_yields_no_adopt() -> None:
    def takeover(*, hold_epoch: int | None) -> OpenTakeover:
        return replace(_takeover(), hold_epoch=hold_epoch)

    def move(view: ChunkState, taken: OpenTakeover | None) -> InterruptedClaimMove:
        return interrupted_claim_move(view, runner_id=_ME, requeued=False, braked=False, takeover=taken)

    assert move(_view(epoch=1), takeover(hold_epoch=1)) is InterruptedClaimMove.HOLD_TAKEN_OVER
    assert move(_view(epoch=2), takeover(hold_epoch=1)) is InterruptedClaimMove.ADOPT  # a re-claim above the ceiling
    assert move(_view(epoch=1), None) is InterruptedClaimMove.ADOPT
    # only the adopt arm reads the takeover
    held = takeover(hold_epoch=1)
    assert move(_view(ChunkStatus.READY, route=None), held) is InterruptedClaimMove.RECLAIM
    assert move(_view(route="r2"), held) is InterruptedClaimMove.RELEASE_OTHER_RUNNER


def test_requeued_resume_waits_out_pause_and_terminal() -> None:
    def move(view: ChunkState) -> InterruptedClaimMove:
        return interrupted_claim_move(view, runner_id=_ME, requeued=True, braked=False)

    assert move(_view(pause=_PAUSE)) is InterruptedClaimMove.HOLD
    assert move(_view(ChunkStatus.PAUSED)) is InterruptedClaimMove.HOLD
    assert move(_view(ChunkStatus.STOPPED)) is InterruptedClaimMove.HOLD
    assert move(_view(ChunkStatus.DONE)) is InterruptedClaimMove.HOLD
    assert move(_view()) is InterruptedClaimMove.RESUME_REQUEUED


def test_interrupted_claim_precedence_when_route_and_holds_overlap() -> None:
    gate = ChunkGate(decision_id="dc_1", node_id="nd_gate", epoch=1)
    held = replace(_takeover(), hold_epoch=1)

    def move(view: ChunkState, *, requeued: bool = False, braked: bool = False) -> InterruptedClaimMove:
        return interrupted_claim_move(view, runner_id=_ME, requeued=requeued, braked=braked, takeover=held)

    assert move(_view(route="r2", pause=_PAUSE, decision=gate), requeued=True) is (InterruptedClaimMove.HOLD_TAKEN_OVER)
    assert move(_view(decision=gate), requeued=True, braked=True) is InterruptedClaimMove.HOLD_TAKEN_OVER
    assert move(_view(route="r2", decision=gate)) is InterruptedClaimMove.HOLD
    assert move(_view(ChunkStatus.READY, route="r2"), braked=False) is InterruptedClaimMove.RECLAIM
    assert move(_view(ChunkStatus.READY, route="r2"), braked=True) is InterruptedClaimMove.HOLD
    assert move(_view(), braked=True) is InterruptedClaimMove.HOLD_TAKEN_OVER


def test_owns_node_entry_epochs() -> None:
    def owns(view: ChunkState, *, local: int, tenure: bool = True) -> bool:
        return owns_node_entry(view, local_epoch=local, open_escalation_epoch=None, lease_in_binding_tenure=tenure)

    assert owns(_view(epoch=3), local=3)  # the runner's own epoch
    assert not owns(_view(epoch=4), local=3)  # a newer hub epoch is ADVANCE's
    assert owns(_view(epoch=4, restart_epochs=[4]), local=3)  # the current restart entry
    assert owns(_view(epoch=None), local=0, tenure=False)  # a first claim, no lease in tenure


def test_same_epoch_adopt_holds_over_unflushed_escalation() -> None:
    view = _view(epoch=3)
    assert not owns_node_entry(view, local_epoch=3, open_escalation_epoch=3, lease_in_binding_tenure=True)
    assert owns_node_entry(view, local_epoch=3, open_escalation_epoch=2, lease_in_binding_tenure=True)
    # A newer hub epoch is still ADVANCE's, escalation or not.
    assert not owns_node_entry(_view(epoch=4), local_epoch=3, open_escalation_epoch=3, lease_in_binding_tenure=True)


def test_recovery_owner() -> None:
    assert recovery_owner(None) is None
    assert recovery_owner(_lease(harness_id="oc")) == "oc"


def test_adopt_enters_a_node_the_latest_lease_did_not_run_unless_it_is_a_restart_entry() -> None:
    held = ChunkState(chunk_id="ch_1", status=ChunkStatus.RUNNING, route_runner_id=_ME, latest_epoch=1)
    restarted = ChunkState(
        chunk_id="ch_1", status=ChunkStatus.RUNNING, route_runner_id=_ME, latest_epoch=2, restart_epochs=[2]
    )
    assert adopt_enters_node(_lease(), "failed", held, "nd_review") is True
    assert adopt_enters_node(_lease(), "failed", held, "nd_build") is False
    assert adopt_enters_node(None, None, held, "nd_build") is False
    assert adopt_enters_node(_lease(), "failed", restarted, "nd_review") is False


@pytest.mark.parametrize(
    ("reason", "enters"), [("transitioned", True), ("parked", False), ("failed", False), (None, False)]
)
def test_adopt_enters_the_same_node_only_after_its_step_transitioned(reason: str | None, enters: bool) -> None:
    """``parked`` stays out, though it completes a step elsewhere: its same-node park paths are untraced."""
    held = ChunkState(chunk_id="ch_1", status=ChunkStatus.RUNNING, route_runner_id=_ME, latest_epoch=1)
    restarted = ChunkState(
        chunk_id="ch_1", status=ChunkStatus.RUNNING, route_runner_id=_ME, latest_epoch=2, restart_epochs=[2]
    )
    assert adopt_enters_node(_lease(), reason, held, "nd_build") is enters
    assert adopt_enters_node(_lease(), reason, restarted, "nd_build") is False


# --- minting ---------------------------------------------------------------------------------- #


def _node(*, harnesses: list[str] | None = None) -> EnvelopeNode:
    node = make_envelope("ch_1", "build", node_id="nd_build", choices=[("pass", "ok")]).node
    return replace(node, session_harnesses=harnesses or [])


def test_mint_owner_source_precedence() -> None:
    resume = SessionReference("cc", "sess-a")
    select = _node(harnesses=["cc", "oc"])
    assert mint_owner_source(resume, "oc", select) is MintOwnerSource.RESUME
    assert mint_owner_source(None, "oc", select) is MintOwnerSource.EXPLICIT
    assert mint_owner_source(None, None, select) is MintOwnerSource.SELECT
    assert mint_owner_source(None, None, _node()) is MintOwnerSource.DEFAULT


def test_next_lease_epoch_above_hub_floor() -> None:
    assert next_lease_epoch(0, 5) == 6  # a chunk this runner never drove
    assert next_lease_epoch(7, 5) == 8
    assert next_lease_epoch(3, 3) == 4


def test_resolved_retries_max() -> None:
    assert resolved_retries_max(0, 4, 2) == 0
    assert resolved_retries_max(None, 4, 2) == 4
    assert resolved_retries_max(None, None, 2) == 2


def test_escalation_mint_refused_while_open() -> None:
    open_escalation = ParkedEscalation(
        lease_id="lease_1", chunk_id="ch_1", node_id="nd_build", epoch=1, session_id=None, closed_at=_NOW
    )
    assert not escalation_mint_admitted(open_escalation)
    assert escalation_mint_admitted(None)


def test_carried_owner_move() -> None:
    assert carried_owner_move("cc", []) is CarriedOwnerMove.KEEP
    assert carried_owner_move("cc", ["oc", "cc"]) is CarriedOwnerMove.KEEP
    assert carried_owner_move("cc", ["oc"]) is CarriedOwnerMove.REFUSE
    assert carried_owner_move(None, ["oc"]) is CarriedOwnerMove.SELECT
    assert carried_owner_move(None, []) is CarriedOwnerMove.SELECT


# --- failing and escalating ------------------------------------------------------------------- #


def test_failure_move_precedence() -> None:
    def move(*, retried: int = 0, blocked: bool = False, detached: bool = False, braked: bool = False) -> FailureMove:
        return failure_move(retried=retried, retries_max=2, owner_blocked=blocked, detached=detached, braked=braked)

    assert move() is FailureMove.RETRY
    assert move(retried=2) is FailureMove.ESCALATE_EXHAUSTED
    assert move(retried=2, braked=True) is FailureMove.DEFER  # an exhausted escalation waits out the brake
    assert move(blocked=True) is FailureMove.ESCALATE_OWNER_UNRESOLVABLE
    assert move(blocked=True, braked=True) is FailureMove.DEFER
    assert move(retried=2, detached=True, braked=True) is FailureMove.ABANDON


def test_routed_away_abandons_before_retry() -> None:
    assert failure_move(retried=0, retries_max=2, owner_blocked=False, detached=True, braked=False) is (
        FailureMove.ABANDON
    )


def test_routed_away() -> None:
    assert not routed_away(_view(), _ME)
    assert routed_away(_view(route="r2"), _ME)
    assert routed_away(_view(route=None), _ME)


def test_owner_unresolvable_closure() -> None:
    minted = owner_unresolvable_closure(_lease(spawned=False), unavailable=True)
    assert (minted.owner_status, minted.closure_reason) == ("unavailable", ESCALATION_MINT)
    ran = owner_unresolvable_closure(_lease(), unavailable=False)
    assert (ran.owner_status, ran.closure_reason) == ("unknown", None)


def test_in_place_escalation_move() -> None:
    assert in_place_escalation_move(detached=True, braked=True) is InPlaceEscalationMove.ABANDON
    assert in_place_escalation_move(detached=False, braked=True) is InPlaceEscalationMove.DEFER
    assert in_place_escalation_move(detached=False, braked=False) is InPlaceEscalationMove.ESCALATE


# --- dormant sessions ------------------------------------------------------------------------- #


def test_restart_disposition() -> None:
    assert restart_disposition(_view(pause=_PAUSE), _ME, fenced=True) is RestartDisposition.PARK
    assert restart_disposition(_view(), _ME, fenced=True) is RestartDisposition.PREEMPT
    assert restart_disposition(_view(), _ME, fenced=False) is RestartDisposition.RESTART
    assert restart_disposition(_view(route="r2", pause=_PAUSE), _ME, fenced=True) is RestartDisposition.ABANDON
    assert restart_disposition(_view(ChunkStatus.NEEDS_HUMAN), _ME, fenced=False) is RestartDisposition.ABANDON


def test_fenced_out_by_newer_epoch_or_level_restart_unless_held() -> None:
    lease = _lease(epoch=2)
    free = Fenced(TakeoverHolds())
    assert free.out(_view(epoch=3), lease)
    assert free.out(_view(epoch=2, restart_epochs=[2]), lease)
    assert not free.out(_view(epoch=2, restart_epochs=[1]), lease)
    held = Fenced(TakeoverHolds.of([_takeover(reference_epoch=2)]))
    assert not held.out(_view(epoch=3), lease)
    # A restart defers for a taken-over open lease, but not for one above the takeover's reach.
    assert Fenced(TakeoverHolds.of([_takeover(reference_epoch=1)])).out(_view(epoch=3), lease)


def test_pause_park_settled() -> None:
    park = PausePark(lease_id="lease_1", chunk_id="ch_1", parked_at=_NOW, interrupted_elicitation_id=7)
    deadline = _NOW + timedelta(seconds=5)
    assert not pause_park_drain_expired(park, now=deadline - timedelta(seconds=1), drain_seconds=5)
    assert pause_park_drain_expired(park, now=deadline, drain_seconds=5)
    named = PendingElicitation(
        id=7,
        lease_id="lease_1",
        epoch=1,
        pid=None,
        process_start_time=None,
        pgid=None,
        output_path="/tmp/out",
        first_launched_at=_NOW,
        relaunch_count=0,
    )
    assert park_names_elicitation(park, named)
    assert not park_names_elicitation(park, None)
    other = replace(named, id=8)
    assert not park_names_elicitation(park, other)
    unnamed = PausePark(lease_id="lease_1", chunk_id="ch_1", parked_at=_NOW, interrupted_elicitation_id=None)
    assert not park_names_elicitation(unnamed, named)


def test_unpause_move_ladder() -> None:
    def move(
        view: ChunkState, *, braked: bool = False, ask: bool = False, judge: bool = False, warm: bool = True
    ) -> UnpauseMove:
        return unpause_move(view, _ME, braked=braked, ask_parked=ask, judge_parked=judge, has_env_and_session=warm)

    assert move(_view(), braked=True) is UnpauseMove.WAIT
    # The brake outranks the ask-parked clear: the pause-park stands until the brake lifts.
    assert move(_view(), braked=True, ask=True) is UnpauseMove.WAIT
    assert move(_view(), braked=True, judge=True) is UnpauseMove.WAIT

    assert move(_view(pause=_PAUSE)) is UnpauseMove.WAIT
    assert move(_view(route="r2")) is UnpauseMove.WAIT
    assert move(_view(), ask=True, judge=True) is UnpauseMove.CLEAR_AWAIT_ANSWER
    assert move(_view(), judge=True, warm=False) is UnpauseMove.RELAUNCH_JUDGE
    assert move(_view(), warm=False) is UnpauseMove.CANNOT_RESUME
    assert move(_view()) is UnpauseMove.WAKE


def test_answer_ready() -> None:
    base = HubQuestion(
        question_id="qn_1", chunk_id="ch_1", runner_id=_ME, epoch=1, question="?", asked_at="2026-10-04T12:00:00Z"
    )
    assert not answer_ready(base)
    assert not answer_ready(replace(base, answered=True))
    assert answer_ready(replace(base, answered=True, answer="yes"))


# --- held chunks ------------------------------------------------------------------------------ #


def test_apply_move() -> None:
    nxt = make_envelope("ch_1", "review", node_id="nd_review", choices=[("pass", "ok")])
    assert apply_move(ApplyOutcome.NEXT, nxt, hold=None) is ApplyMove.ENTER_NEXT
    assert apply_move(ApplyOutcome.NEXT, None, hold=None) is ApplyMove.NONE
    assert apply_move(ApplyOutcome.HUB_NODE_TAKEN, None, hold=SpawnHold.PAUSED) is ApplyMove.HOLD_FOR_HUB_NODE
    assert apply_move(ApplyOutcome.MIGRATED, None, hold=None) is ApplyMove.RELEASE_MIGRATED
    assert apply_move(ApplyOutcome.DONE, None, hold=SpawnHold.PAUSED) is ApplyMove.RELEASE_DONE
    assert apply_move(ApplyOutcome.PARKED_AT_GATE, None, hold=None) is ApplyMove.HOLD_AT_GATE


def test_next_under_chunk_pause_holds() -> None:
    assert (
        apply_move(
            ApplyOutcome.NEXT,
            make_envelope("ch_1", "review", node_id="nd_review", choices=[("pass", "ok")]),
            hold=SpawnHold.PAUSED,
        )
        is ApplyMove.HOLD_PAUSED
    )


def test_held_chunk_reads_local_epoch_only_for_a_running_chunk() -> None:
    assert held_chunk_reads_local_epoch(_view(epoch=2))
    assert not held_chunk_reads_local_epoch(_view(epoch=None))
    assert not held_chunk_reads_local_epoch(_view(ChunkStatus.DELIVERING, epoch=2))


def test_held_chunk_move_table() -> None:
    def move(view: ChunkState, *, local: int = 1) -> HeldChunkMove:
        return held_chunk_move(
            view,
            runner_id=_ME,
            local_latest_epoch=local,
            lease_in_binding_tenure=True,
            taken_over=False,
        )

    resolved = ChunkGate(decision_id="dc_1", node_id="nd_gate", epoch=1, resolved_choice="ok")
    assert move(_view(ChunkStatus.DONE)) is HeldChunkMove.RELEASE_DONE
    assert move(_view(ChunkStatus.STOPPED)) is HeldChunkMove.RELEASE_STOPPED
    assert move(_view(ChunkStatus.WAITING_ON_HUMAN, route="r2", decision=resolved)) is (
        HeldChunkMove.RELEASE_DETACHED_GATE
    )
    assert move(_view(ChunkStatus.WAITING_ON_HUMAN, decision=resolved)) is HeldChunkMove.RESOLVE_GATE
    transitioned = replace(resolved, transitioned=True)
    assert move(_view(ChunkStatus.WAITING_ON_HUMAN, decision=transitioned)) is HeldChunkMove.HOLD
    assert move(_view(epoch=2), local=1) is HeldChunkMove.SPAWN_ADVANCED
    assert move(_view(epoch=1), local=1) is HeldChunkMove.HOLD  # same epoch: a just-escalated chunk
    assert move(_view(ChunkStatus.DELIVERING)) is HeldChunkMove.POLL_HUB_NODE


def test_advance_holds_first_claim_for_fill_but_enters_a_genuinely_advanced_node() -> None:
    view = _view(epoch=1)
    for tenure, expected in ((False, HeldChunkMove.HOLD), (True, HeldChunkMove.SPAWN_ADVANCED)):
        assert (
            held_chunk_move(
                view,
                runner_id=_ME,
                local_latest_epoch=0,
                lease_in_binding_tenure=tenure,
                taken_over=False,
            )
            is expected
        )
    restarted = _view(epoch=2, restart_epochs=[2])
    assert (
        held_chunk_move(
            restarted,
            runner_id=_ME,
            local_latest_epoch=1,
            lease_in_binding_tenure=True,
            taken_over=False,
        )
        is HeldChunkMove.HOLD
    )


@pytest.mark.parametrize(
    ("route", "with_decision", "expected"),
    [
        # No decision never detaches a gate, whether the route is unset or foreign.
        (None, False, HeldChunkMove.HOLD),
        ("r2", False, HeldChunkMove.HOLD),
        # An unset route reads as routed away: a decision under it detaches.
        (None, True, HeldChunkMove.RELEASE_DETACHED_GATE),
    ],
)
def test_held_chunk_move_detaches_a_gate_only_with_a_decision_routed_away(
    route: str | None, with_decision: bool, expected: HeldChunkMove
) -> None:
    decision = (
        ChunkGate(decision_id="dc_1", node_id="nd_gate", epoch=1, resolved_choice="ok") if with_decision else None
    )
    view = _view(ChunkStatus.WAITING_ON_HUMAN, route=route, decision=decision)
    assert (
        held_chunk_move(
            view,
            runner_id=_ME,
            local_latest_epoch=1,
            lease_in_binding_tenure=True,
            taken_over=False,
        )
        is expected
    )


def test_takeover_suppresses_only_session_arms() -> None:
    def move(view: ChunkState) -> HeldChunkMove:
        return held_chunk_move(
            view,
            runner_id=_ME,
            local_latest_epoch=1,
            lease_in_binding_tenure=True,
            taken_over=True,
        )

    resolved = ChunkGate(decision_id="dc_1", node_id="nd_gate", epoch=1, resolved_choice="ok")
    assert move(_view(ChunkStatus.WAITING_ON_HUMAN, decision=resolved)) is HeldChunkMove.HOLD
    assert move(_view(epoch=2)) is HeldChunkMove.HOLD
    assert move(_view(ChunkStatus.DONE)) is HeldChunkMove.RELEASE_DONE
    assert move(_view(ChunkStatus.STOPPED)) is HeldChunkMove.RELEASE_STOPPED
    assert move(_view(ChunkStatus.DELIVERING)) is HeldChunkMove.POLL_HUB_NODE


def test_gate_resolution_epoch_follows_the_current_claim() -> None:
    decision = ChunkGate(decision_id="dc_1", node_id="nd_gate", epoch=1, resolved_choice="ok")
    assert gate_resolution_epoch(None, decision) == 1
    assert gate_resolution_epoch(1, decision) == 1
    assert gate_resolution_epoch(2, decision) == 2


def test_gate_resolution_lease_id() -> None:
    assert gate_resolution_lease_id(_lease(epoch=2), 2) == "lease_1"
    assert gate_resolution_lease_id(_lease(epoch=1), 2) is None
    assert gate_resolution_lease_id(None, 2) is None


# --- the outbound drain ----------------------------------------------------------------------- #


def test_completion_move() -> None:
    assert completion_move(ApplyOutcome.FAILURE, capped=True) is CompletionMove.FAIL
    assert completion_move(ApplyOutcome.NEXT, capped=False) is CompletionMove.CLOSE_AND_APPLY
    assert completion_move(ApplyOutcome.DONE, capped=True) is CompletionMove.CLOSE_AND_APPLY


def test_spend_cap_escalation_is_local() -> None:
    # Capped at an advancing step: closed escalated — the escalation reads open locally — and the
    # next node is not entered.
    assert completion_move(ApplyOutcome.NEXT, capped=True) is CompletionMove.ESCALATE_SPEND_CAP
    closure = COMPLETION_CLOSURES[CompletionMove.ESCALATE_SPEND_CAP]
    assert (closure.reason, closure.escalation_cause) == ("escalated", "spend-cap")
    assert cause_of(closure.reason, closure.escalation_cause) == "spend-cap"
    assert COMPLETION_CLOSURES[CompletionMove.CLOSE_AND_APPLY] == CompletionClosure(LeaseClosureReason.TRANSITIONED)


def test_decision_move() -> None:
    assert decision_move(ApplyOutcome.FAILURE) is DecisionMove.FAIL
    assert decision_move(ApplyOutcome.PARKED_AT_GATE) is DecisionMove.CLOSE_PARKED


def test_spend_cap_reached_and_detail() -> None:
    cost = replace(ChunkSpend.zero(), cost_usd=7.0)
    assert spend_cap_reached(cost, 5.0)
    assert spend_cap_reached(cost, 7.0)
    assert not spend_cap_reached(cost, 7.01)
    assert not spend_cap_reached(cost, None)
    assert spend_cap_detail(cost, 5.0) == "spend cap $5.00 reached (spend $7.00)"
    partial = replace(cost, cost_partial=True)
    assert spend_cap_detail(partial, 5.0) == "spend cap $5.00 reached (spend $7.00+)"


def test_an_estimate_alone_reaches_the_spend_cap() -> None:
    estimated = replace(ChunkSpend.zero(), estimated_cost_usd=6.0)
    assert spend_cap_reached(estimated, 5.0)
    assert spend_cap_detail(estimated, 5.0) == "spend cap $5.00 reached (spend ~$6.00)"
    mixed = replace(ChunkSpend.zero(), cost_usd=3.0, estimated_cost_usd=2.0, cost_partial=True)
    assert spend_cap_reached(mixed, 5.0)
    assert spend_cap_detail(mixed, 5.0) == "spend cap $5.00 reached (spend ~$5.00+)"


def test_a_billed_only_row_set_never_marks_partial() -> None:
    """A row with an estimate but no billed amount is not PARTIAL; only a row with neither is."""
    billed = replace(ChunkSpend.zero(), cost_usd=7.0, estimated_cost_usd=0.0)
    assert spend_cap_detail(billed, 5.0) == "spend cap $5.00 reached (spend ~$7.00)"


# --- loop steps ------------------------------------------------------------------------------- #


def test_reap_move_table() -> None:
    def move(lease: Lease, **kw: bool) -> ReapMove:
        flags = {"taken_over": False, "parked": False, "alive": True, "stale": False, "braked": False, **kw}
        return reap_move(lease, shell_phase=None, **flags)

    assert move(_lease(), taken_over=True, stale=True) is ReapMove.SKIP
    assert move(_lease(), parked=True, stale=True) is ReapMove.SKIP  # held, not reaped
    assert move(_lease(spawned=False)) is ReapMove.REAP_UNSPAWNED
    assert move(_lease(spawned=False), braked=True) is ReapMove.REAP_UNSPAWNED  # crash residue, not deferred
    assert move(_lease(), alive=False) is ReapMove.LEAVE_EXITED
    assert move(_lease()) is ReapMove.RUN_ON
    assert move(_lease(), stale=True) is ReapMove.REAP_STALLED
    assert move(_lease(), stale=True, braked=True) is ReapMove.DEFER
    # Past its time limit: judged after unspawned and exited, ahead of stale.
    assert move(_lease(), over_limit=True) is ReapMove.REAP_OVER_LIMIT
    assert move(_lease(), over_limit=True, stale=True) is ReapMove.REAP_OVER_LIMIT
    assert move(_lease(), over_limit=True, braked=True) is ReapMove.DEFER
    assert move(_lease(spawned=False), over_limit=True) is ReapMove.REAP_UNSPAWNED
    assert move(_lease(), over_limit=True, alive=False) is ReapMove.LEAVE_EXITED
    for hold in ("taken_over", "parked", "pending_submission"):
        assert move(_lease(), over_limit=True, **{hold: True}) is ReapMove.SKIP


def test_resumable_exclusions() -> None:
    def ok(lease: Lease, excluded_by: str | None = None) -> bool:
        def holding(name: str) -> set[str]:
            return {"lease_1"} if name == excluded_by else set()

        return resumable(
            lease,
            parked=holding("parked"),
            pending_submission=holding("pending_submission"),
            eliciting=holding("eliciting"),
            backing_off=holding("backing_off"),
            taken_over=False,
        )

    assert ok(_lease())
    assert not ok(_lease(spawned=False))
    for name in ("parked", "pending_submission", "eliciting", "backing_off"):
        assert not ok(_lease(), name)


def test_takeover_chunk_never_resumed() -> None:
    assert not resumable(
        _lease(),
        parked=set[str](),
        pending_submission=set[str](),
        eliciting=set[str](),
        backing_off=set[str](),
        taken_over=True,
    )


def test_crash_orphaned() -> None:
    assert crash_orphaned(_lease(), session_ended=False, alive=False, stale=False)
    assert not crash_orphaned(_lease(), session_ended=True, alive=False, stale=False)
    assert not crash_orphaned(_lease(), session_ended=False, alive=True, stale=False)
    assert not crash_orphaned(_lease(), session_ended=False, alive=False, stale=True)


def test_lease_reconcile_move() -> None:
    def move(
        view: ChunkState, *, lease: Lease | None = None, parked: set[str] | None = None, fenced: bool = False
    ) -> LeaseReconcileMove:
        return lease_reconcile_move(
            view, lease or _lease(), runner_id=_ME, pause_parked=parked or set[str](), fenced=fenced
        )

    assert move(_view(ChunkStatus.STOPPED)) is LeaseReconcileMove.ABANDON
    assert move(_view(route="r2"), fenced=True) is LeaseReconcileMove.ABANDON
    assert move(_view(pause=_PAUSE), fenced=True) is LeaseReconcileMove.PARK  # a pause outranks a move
    assert move(_view(pause=_PAUSE), parked={"lease_1"}) is LeaseReconcileMove.NONE  # parks once
    assert move(_view(), fenced=True) is LeaseReconcileMove.PREEMPT
    assert move(_view()) is LeaseReconcileMove.NONE


def test_park_paused_skips_unspawned() -> None:
    assert (
        lease_reconcile_move(
            _view(pause=_PAUSE), _lease(spawned=False), runner_id=_ME, pause_parked=set[str](), fenced=False
        )
        is LeaseReconcileMove.NONE
    )


def test_advance_move_precedence() -> None:
    def move(lease: Lease | None = None, /, **kw: bool) -> AdvanceMove:
        flags = {
            "taken_over": False,
            "resume_marked": False,
            "pending_submission": False,
            "pause_parked": False,
            "ask_parked": False,
            "backing_off": False,
            "alive": False,
            **kw,
        }
        return advance_move(lease or _lease(), **flags)

    every: dict[str, bool] = {
        "resume_marked": True,
        "pending_submission": True,
        "pause_parked": True,
        "ask_parked": True,
    }
    assert move(taken_over=True, **every) is AdvanceMove.SKIP_TAKEN_OVER
    assert move(_lease(spawned=False), **every) is AdvanceMove.SKIP_UNSPAWNED
    assert move(**every) is AdvanceMove.SKIP_RESUME_MARKED
    assert move(pending_submission=True, pause_parked=True) is AdvanceMove.SKIP_PENDING_SUBMISSION
    # An operator's resume goes ahead of the rest of an overload wait.
    assert move(pause_parked=True, ask_parked=True, backing_off=True) is AdvanceMove.ON_UNPAUSE
    assert move(ask_parked=True, backing_off=True) is AdvanceMove.ON_ANSWER
    assert move(backing_off=True, alive=True) is AdvanceMove.ON_OVERLOAD_BACKOFF
    assert move(alive=True) is AdvanceMove.RUNNING
    assert move() is AdvanceMove.EXITED


def test_mismatched_advance_parks_only_a_dead_identified_worker_with_an_ask() -> None:
    lease = replace(_lease(), pid=123, process_start_time="start", pgid=123)
    flags = {
        "taken_over": True,
        "resume_marked": True,
        "pending_submission": True,
        "pause_parked": True,
        "ask_parked": True,
        "backing_off": True,
        "alive": False,
        "mismatched": True,
        "dormant": True,
        "unforwarded_ask": True,
    }
    assert advance_move(lease, **flags) is AdvanceMove.PARK_MISMATCHED_ASK
    assert advance_move(lease, **(flags | {"recovering": True})) is AdvanceMove.SKIP_RECOVERING
    assert advance_move(lease, **(flags | {"dormant": False})) is AdvanceMove.HOLD_MISMATCH
    assert advance_move(lease, **(flags | {"unforwarded_ask": False})) is AdvanceMove.HOLD_MISMATCH
    assert advance_move(replace(lease, pgid=None), **flags) is AdvanceMove.HOLD_MISMATCH
    assert advance_move(replace(lease, pid=None, process_start_time=None, pgid=None), **flags) is (
        AdvanceMove.HOLD_MISMATCH
    )


def test_free_slots_never_read_below_zero() -> None:
    assert free_slots(4, 1) == 3
    assert free_slots(4, 4) == 0
    assert free_slots(2, 5) == 0


# --- sessions and harness selection ----------------------------------------------------------- #


def test_resume_inherits_stamps() -> None:
    lease = replace(_lease(), resolved_model="opus", resolved_effort="high", resolved_compaction_window="1m")
    resumed = ResumedSession(session=SessionReference("cc", "sess-a"), lease=lease)
    assert resumed.inherited_stamps() == ("opus", "high", "1m")
    assert ResumedSession(session=SessionReference("cc", "sess-a"), lease=None).inherited_stamps() == (None, None, None)


def test_select_harness_strict_and_skips() -> None:
    node = _node(harnesses=["cc"])
    assert not selection_is_strict(node)
    assert not selection_is_strict(replace(node, session_model=["opus"]))
    assert selection_is_strict(replace(node, session_model=["blizzard:deep"]))
    assert selection_is_strict(replace(node, session_harnesses=["cc", "oc"], session_model=["opus"]))
    assert member_skip_reason(healthy=False, maps_authored_tier=False) == "unhealthy"
    assert member_skip_reason(healthy=True, maps_authored_tier=False) == "no-authored-tier"
    assert member_skip_reason(healthy=True, maps_authored_tier=True) is None


def test_resume_target_cases() -> None:
    head = SessionReference("cc", "sess-head")
    exc = UnavailableHarnessError("cc", "model resolution")
    plain = replace(_node(), session=SessionMode.RESUME, session_name=None)
    pooled = replace(plain, session_name="impl")
    fresh = replace(plain, session=SessionMode.FRESH)

    assert resume_target(fresh, candidate=head) == ResumeTarget(session=None)
    assert resume_target(plain) == ResumeTarget(session=None)
    assert resume_target(plain, candidate=head) == ResumeTarget(session=head)
    assert resume_target(plain, candidate=head, owner_exc=exc) == ResumeTarget(
        session=None, owner_unresolvable=(head, exc)
    )
    assert resume_target(pooled) == ResumeTarget(session=None)  # an empty pool mints its head
    assert resume_target(pooled, candidate=head) == ResumeTarget(session=head)
    assert resume_target(pooled, candidate=head, breach="max_invocations") == ResumeTarget(session=None)
    assert resume_target(pooled, candidate=head, breach="owner-unresolvable", owner_exc=exc) == ResumeTarget(
        session=None, owner_unresolvable=(head, exc)
    )


def test_rotation_breach_order() -> None:
    rotate = RotateBounds(max_context_tokens=100, max_invocations=3, max_transcript_bytes=1000)
    assert rotation_breach(rotate, context_tokens=101, invocations=4, transcript_bytes=1001) == "max_context_tokens"
    assert rotation_breach(rotate, context_tokens=100, invocations=4, transcript_bytes=1001) == "max_invocations"
    assert rotation_breach(rotate, context_tokens=None, invocations=3, transcript_bytes=1001) == "max_transcript_bytes"
    # An unreadable signal is never a breach.
    assert rotation_breach(rotate, context_tokens=None, invocations=None, transcript_bytes=None) is None
    assert rotation_breach(RotateBounds(), context_tokens=10**9, invocations=10**9, transcript_bytes=10**9) is None
    assert model_drifted("opus", "sonnet")
    assert not model_drifted(None, "sonnet")
    assert not model_drifted("opus", None)
    assert not model_drifted("opus", "opus")
    assert model_breach_reason("opus", None, strict=True) == "no-authored-tier"
    assert model_breach_reason("opus", None, strict=False) is None
    assert model_breach_reason("opus", "sonnet", strict=True) == "model-drift"
    assert model_breach_reason("opus", "opus", strict=True) is None


_ELICITATION = object()
_LIMIT = object()
_OVERLOAD = object()
_ASK = object()


@pytest.mark.parametrize(
    ("elicitation", "still_pending", "expected"),
    [
        (None, False, Classify()),
        (None, True, Classify()),
        (_ELICITATION, True, AwaitElicitation()),
        (_ELICITATION, False, CollectElicitation(_ELICITATION)),
    ],
)
def test_exited_worker_elicitation_move(elicitation: object | None, still_pending: bool, expected: object) -> None:
    assert exited_worker_elicitation_move(elicitation=elicitation, still_pending=still_pending) == expected


@pytest.mark.parametrize(
    ("limit", "overload", "expected"),
    [
        (_LIMIT, None, ParkOnUsageLimit(_LIMIT)),
        (_LIMIT, _OVERLOAD, ParkOnUsageLimit(_LIMIT)),
        (None, _OVERLOAD, RecordOverload(_OVERLOAD)),
        (None, None, CloseOverloadStreak()),
    ],
)
def test_exited_worker_classified_move(limit: object | None, overload: object | None, expected: object) -> None:
    assert exited_worker_classified_move(limit=limit, overload=overload) == expected


@pytest.mark.parametrize(
    ("backing_off", "ask", "expected"),
    [
        (True, None, BackOff()),
        (True, _ASK, BackOff()),
        (False, _ASK, ParkOnAsk(_ASK)),
        (False, None, Judge()),
    ],
)
def test_exited_worker_settled_move(backing_off: bool, ask: object | None, expected: object) -> None:
    assert exited_worker_settled_move(backing_off=backing_off, ask=ask) == expected
