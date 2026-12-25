"""The flow record's one-transaction writes (component tier). A turn, judged on the standing read in a unit locking the
submission's chunk and its flows, is taken only when its submission is open, free of an open turn, on flows no other
turn holds, and behind no eligible arrival, and several flows are taken together or not at all. A turn's end commits with the writes that route its answer — a transition, a bounce and escalation, or a
poll row — or not at all, and a fenced exit still ends the turn with ``withdrawal_for``'s closure. Every hub-node
escalation writes the visit's epoch plus one. A landing on a flow writes its five rows once, and a lever withdraws a
waiting submission and leaves a mid-turn one to its turn."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import Table, func, select

from tests.support.chunk_stores import ChunkStores
from tests.support.scaffolding import (
    HubHarness,
    build_hub,
    chunk_stores,
    chunk_unit,
    flow_unit,
    hub_scoped,
    hub_store_connections,
    ingest,
)
from winter_fleet.foundation.hub_event_types import FlowChangeKind
from winter_fleet.hub.domain.chunk.flow_writes import FlowFactWritten, OpenSubmission
from winter_fleet.hub.domain.chunk.flow_writes import waiting as pick_waiting
from winter_fleet.hub.domain.chunk.model import ChunkFacts, WorkRef, decide_close_enqueue
from winter_fleet.hub.domain.chunk.ports.escalations import BounceEscalationOutcome
from winter_fleet.hub.domain.chunk.ports.fence import EpochAdmission
from winter_fleet.hub.domain.delivery.flows import (
    FlowLanding,
    FlowResource,
    LandingWrite,
    Submission,
    TurnEvent,
    withdrawal_for,
)
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal.flow_store import FlowStore

_MAIN = FlowResource("re_a", "main")
_OTHER = FlowResource("re_b", "master")
_NODE = "nd_deliver"
_HUB_RUNNER = "hub"


def _flow_id(submission: Submission) -> str:
    (flow,) = submission.flows
    return flow.flow_id


class _Abort(Exception):
    """Raised inside a turn's ending transaction to roll it back."""


@dataclass(frozen=True)
class _World:
    hub: HubHarness
    flows: FlowStore
    chunks: ChunkStores

    def chunk(self, ref: str = "12") -> str:
        return ingest(self.hub, [{"source": "default", "ref": ref}])

    def submit(self, chunk_id: str, *resources: FlowResource, generation: int = 0) -> Submission:
        with chunk_unit(hub_store_connections(self.hub.engine), chunk_id) as unit:
            submission = self.flows.submit(
                chunk_id,
                node_id=_NODE,
                epoch=0,
                generation=generation,
                resources=list(resources),
                at=self.hub.clock.now(),
                transaction=unit,
            )
        assert submission is not None
        return submission

    def take(self, submission: Submission, *, passed_over: frozenset[str] = frozenset()) -> str | None:
        """Take ``submission``'s turn as the reconcile does: in a unit locking its chunk and its flows, when the
        standing re-read there lets it."""
        with flow_unit(hub_store_connections(self.hub.engine), submission) as unit:
            standing = self.flows.queue_standing(submission.submission_id, transaction=unit)
            if standing is None or not standing.may_take_turn(passed_over):
                return None
            return self.flows.take_turn(
                submission.submission_id, terms=(), at=self.hub.clock.now(), transaction=unit
            ).turn_id

    def count(self, table: Table) -> int:
        with self.hub.engine.connect() as conn:
            return int(conn.execute(hub_scoped(select(func.count()).select_from(table))).scalar() or 0)

    def closed(self, submission: Submission) -> str | None:
        visit = self.flows.submission_for_visit(submission.chunk_id, node_id=submission.node_id, epoch=submission.epoch)
        assert visit is not None
        return visit.closed

    def kinds(self, submission: Submission) -> list[tuple[str, str | None]]:
        return [(f.kind, f.outcome) for f in self.flows.facts_of(submission.submission_id)]

    def stop(self, chunk_id: str) -> None:
        assert self.hub.client.post(f"/api/chunks/{chunk_id}/stop", json={"by": "operator"}).status_code == 202


@pytest.fixture
def world(tmp_path: Path) -> _World:
    hub = build_hub(tmp_path)
    return _World(hub, FlowStore(hub_store_connections(hub.engine), hub.clock), chunk_stores(hub.engine, hub.clock))


# --- taking a turn ----------------------------------------------------------------------------------------------------


def test_a_turn_writes_a_turn_started_fact_per_flow_it_takes(world: _World) -> None:
    submission = world.submit(world.chunk(), _MAIN, _OTHER)

    turn_id = world.take(submission)

    assert turn_id is not None
    assert [t.turn_id for t in world.flows.open_turns()] == [turn_id]
    assert world.kinds(submission) == [("submitted", None)] * 2 + [("turn-started", None)] * 2


def test_a_busy_flow_refuses_a_turn_to_a_submission_it_passed_over(world: _World) -> None:
    first = world.submit(world.chunk("12"), _MAIN)
    second = world.submit(world.chunk("13"), _MAIN)
    assert world.take(first) is not None

    assert world.take(second, passed_over=frozenset({first.submission_id})) is None


def test_a_visit_with_an_open_turn_takes_no_second(world: _World) -> None:
    submission = world.submit(world.chunk(), _MAIN)
    assert world.take(submission) is not None

    assert world.take(submission) is None
    assert len(world.flows.open_turns()) == 1


def test_a_closed_submission_takes_no_turn(world: _World) -> None:
    submission = world.submit(world.chunk())
    with flow_unit(hub_store_connections(world.hub.engine), submission) as unit:
        world.flows.close(submission.submission_id, outcome="superseded", at=world.hub.clock.now(), transaction=unit)

    assert world.take(submission) is None


def test_an_earlier_arrival_not_passed_over_keeps_the_turn_from_a_later_one(world: _World) -> None:
    earlier = world.submit(world.chunk("12"), _MAIN)
    later = world.submit(world.chunk("13"), _MAIN)

    assert world.take(later) is None
    assert world.take(later, passed_over=frozenset({earlier.submission_id})) is not None


def test_several_flows_are_taken_together_or_not_at_all(world: _World) -> None:
    holding_other = world.submit(world.chunk("12"), _OTHER)
    both = world.submit(world.chunk("13"), _MAIN, _OTHER)
    assert world.take(holding_other) is not None

    assert world.take(both) is None
    assert world.count(s.hub_turns) == 1
    assert [k for k, _ in world.kinds(both)] == ["submitted", "submitted"]
    alone_on_main = world.submit(world.chunk("14"), _MAIN)
    assert world.take(alone_on_main, passed_over=frozenset({both.submission_id})) is not None


def test_a_visit_holding_nothing_takes_a_turn_whenever_it_has_none_open(world: _World) -> None:
    first = world.submit(world.chunk("12"))
    second = world.submit(world.chunk("13"))

    assert world.take(first) is not None
    assert world.take(second) is not None


# --- ending a turn ----------------------------------------------------------------------------------------------------


def _terminal(world: _World, tx: LockedTransaction, chunk_id: str) -> bool:
    """The domain's terminal verdict, read under ``tx``'s lock, which a hub caller hands the fenced write."""
    return ChunkFacts.terminal_verdict(world.chunks.facts.load_facts(chunk_id, transaction=tx))


def _transition(world: _World, tx: LockedTransaction, chunk_id: str, *, epoch: int = 0) -> bool:
    return world.chunks.hub_exec.record_hub_step_transition(
        chunk_id,
        from_node_id=_NODE,
        to_node_id="nd_done",
        choice_name="landed",
        epoch=epoch,
        admission=EpochAdmission.AT_OR_ABOVE,
        terminal=_terminal(world, tx, chunk_id),
        runner_id=_HUB_RUNNER,
        transition_id=f"tr_{chunk_id}",
        close_decision=decide_close_enqueue([WorkRef("default", "12")], lambda _: True),
        at=world.hub.clock.now(),
        artifacts=[],
        release_route=False,
        transaction=tx,
        starts_next=False,
    ).wrote


def test_a_verdict_commits_its_transition_with_the_turns_end_and_closure(world: _World) -> None:
    submission = world.submit(world.chunk(), _MAIN)
    turn_id = world.take(submission)
    assert turn_id is not None

    with chunk_unit(hub_store_connections(world.hub.engine), submission.chunk_id) as tx:
        assert _transition(world, tx, submission.chunk_id)
        assert world.flows.end_turn(
            turn_id,
            outcome="landed",
            closure="landed",
            event=None,
            at=world.hub.clock.now(),
            transaction=tx,
        ) == (
            FlowFactWritten(
                _flow_id(submission), FlowChangeKind.TURN_ENDED, submission.submission_id, submission.chunk_id, "landed"
            ),
            FlowFactWritten(
                _flow_id(submission), FlowChangeKind.WITHDRAWN, submission.submission_id, submission.chunk_id, "landed"
            ),
        )

    assert world.count(s.transitions) == 1
    assert world.flows.open_turns() == []
    assert world.closed(submission) == "landed"
    assert world.kinds(submission)[-2:] == [("turn-ended", "landed"), ("withdrawn", "landed")]


def test_an_ending_that_fails_writes_neither_its_transition_nor_the_turns_end(world: _World) -> None:
    submission = world.submit(world.chunk(), _MAIN)
    turn_id = world.take(submission)
    assert turn_id is not None

    with pytest.raises(_Abort), chunk_unit(hub_store_connections(world.hub.engine), submission.chunk_id) as tx:
        _transition(world, tx, submission.chunk_id)
        world.flows.end_turn(
            turn_id,
            outcome="landed",
            closure="landed",
            event=None,
            at=world.hub.clock.now(),
            transaction=tx,
        )
        raise _Abort

    assert world.count(s.transitions) == 0
    assert [t.turn_id for t in world.flows.open_turns()] == [turn_id]
    assert world.closed(submission) is None


def test_an_escalation_commits_its_bounce_and_hub_lease_with_the_turns_end_or_not_at_all(world: _World) -> None:
    submission = world.submit(world.chunk(), _MAIN)
    turn_id = world.take(submission)
    assert turn_id is not None

    def escalate(*, fail: bool) -> None:
        with chunk_unit(hub_store_connections(world.hub.engine), submission.chunk_id) as tx:
            world.chunks.escalations.record_bounce(
                submission.chunk_id,
                epoch=1,
                admission=EpochAdmission.ABOVE,
                terminal=False,
                cause="poll-timeout",
                envelope="{}",
                at=world.hub.clock.now(),
                transaction=tx,
            )
            world.chunks.escalations.record_bounce_escalation(
                submission.chunk_id,
                epoch=1,
                admission=EpochAdmission.ABOVE,
                terminal=False,
                runner_id=_HUB_RUNNER,
                takeover_command="",
                at=world.hub.clock.now(),
                cause="bounce-cap",
                detail="crossed",
                transaction=tx,
            )
            world.flows.end_turn(
                turn_id,
                outcome="escalated",
                closure=None,
                event=None,
                at=world.hub.clock.now(),
                transaction=tx,
            )
            if fail:
                raise _Abort

    with pytest.raises(_Abort):
        escalate(fail=True)
    assert (world.count(s.chunk_bounces), world.count(s.escalations), len(world.flows.open_turns())) == (0, 0, 1)

    escalate(fail=False)

    assert (world.count(s.chunk_bounces), world.count(s.escalations), world.flows.open_turns()) == (1, 1, [])
    assert world.closed(submission) is None, "an escalated visit keeps its place"


def test_a_wait_commits_its_poll_row_with_the_turns_end(world: _World) -> None:
    submission = world.submit(world.chunk(), _MAIN)
    turn_id = world.take(submission)
    assert turn_id is not None

    with chunk_unit(hub_store_connections(world.hub.engine), submission.chunk_id) as tx:
        world.chunks.hub_exec.record_hub_node_poll(
            submission.chunk_id,
            node_id=_NODE,
            epoch=0,
            kind="pending",
            at=world.hub.clock.now(),
            transaction=tx,
        )
        world.flows.end_turn(
            turn_id,
            outcome="pending",
            closure=None,
            event=None,
            at=world.hub.clock.now(),
            transaction=tx,
        )

    assert world.count(s.hub_node_poll) == 1
    assert world.flows.turn_outcomes(submission.chunk_id, node_id=_NODE, epoch=0) == ["pending"]
    assert world.closed(submission) is None


def test_consecutive_parked_polls_keep_first_instant_and_advance_latest(world: _World) -> None:
    chunk = world.chunk()
    first = world.hub.clock.now()
    with chunk_unit(hub_store_connections(world.hub.engine), chunk) as tx:
        for at in (first, first + timedelta(minutes=2), first + timedelta(minutes=4)):
            world.chunks.hub_exec.record_hub_node_poll(
                chunk, node_id=_NODE, epoch=0, kind="awaiting-merge", at=at, transaction=tx
            )

    with chunk_unit(hub_store_connections(world.hub.engine), chunk) as tx:
        facts = world.chunks.facts.load_facts(chunk, transaction=tx)
        assert facts is not None
        [poll] = facts.hub_node_poll_history(node_id=_NODE, epoch=0)
        assert (poll.polled_at, poll.last_polled_at) == (first, first + timedelta(minutes=4))


def test_a_fenced_exit_still_ends_the_turn_with_the_closure_withdrawal_for_answers(world: _World) -> None:
    submission = world.submit(world.chunk(), _MAIN)
    turn_id = world.take(submission)
    assert turn_id is not None
    world.stop(submission.chunk_id)
    assert world.closed(submission) is None, "a lever leaves a mid-turn submission to its turn's end"

    with chunk_unit(hub_store_connections(world.hub.engine), submission.chunk_id) as tx:
        assert not _transition(world, tx, submission.chunk_id)
        facts = world.chunks.facts.load_facts(submission.chunk_id, transaction=tx)
        assert facts is not None
        assert world.flows.end_turn(
            turn_id,
            outcome="landed",
            closure=withdrawal_for(facts, submission),
            event=None,
            at=world.hub.clock.now(),
            transaction=tx,
        )

    assert world.count(s.transitions) == 0
    assert world.closed(submission) == "stopped"
    assert world.kinds(submission)[-2:] == [("turn-ended", "landed"), ("withdrawn", "stopped")]


def test_ending_a_turn_twice_writes_nothing_the_second_time(world: _World) -> None:
    submission = world.submit(world.chunk(), _MAIN)
    turn_id = world.take(submission)
    assert turn_id is not None
    overran = TurnEvent(
        kind="hub-action-overran", chunk_id=submission.chunk_id, node_name="deliver", message="", detail={}
    )

    ends: list[tuple[FlowFactWritten, ...] | None] = []
    for _ in range(2):
        with chunk_unit(hub_store_connections(world.hub.engine), submission.chunk_id) as tx:
            ends.append(
                world.flows.end_turn(
                    turn_id,
                    outcome="cut-off",
                    closure=None,
                    event=overran,
                    at=world.hub.clock.now(),
                    transaction=tx,
                )
            )

    assert [end is not None for end in ends] == [True, False]
    assert world.count(s.event_log) == 1
    assert world.kinds(submission).count(("turn-ended", "cut-off")) == 1


def test_a_superseded_turn_closes_its_submission_in_the_same_write(world: _World) -> None:
    submission = world.submit(world.chunk(), _MAIN)
    turn_id = world.take(submission)
    assert turn_id is not None

    with chunk_unit(hub_store_connections(world.hub.engine), submission.chunk_id) as tx:
        world.flows.end_turn(
            turn_id,
            outcome="superseded",
            closure="superseded",
            event=None,
            at=world.hub.clock.now(),
            transaction=tx,
        )

    assert world.closed(submission) == "superseded"
    assert world.flows.turn_outcomes(submission.chunk_id, node_id=_NODE, epoch=0) == ["superseded"]


# --- escalations open the next visit ----------------------------------------------------------------------------------


def test_an_escalation_at_the_visits_epoch_plus_one_writes_and_at_its_own_is_refused(world: _World) -> None:
    chunk_id = world.chunk()

    def escalate(epoch: int) -> BounceEscalationOutcome:
        with chunk_unit(hub_store_connections(world.hub.engine), chunk_id) as tx:
            return world.chunks.escalations.record_bounce_escalation(
                chunk_id,
                epoch=epoch,
                admission=EpochAdmission.ABOVE,
                terminal=False,
                runner_id=_HUB_RUNNER,
                takeover_command="",
                at=world.hub.clock.now(),
                cause="hub-action-stuck",
                detail="cut off three times",
                transaction=tx,
            )

    with chunk_unit(hub_store_connections(world.hub.engine), chunk_id) as tx:
        assert _transition(world, tx, chunk_id, epoch=1), "the hub's lease puts the visit at epoch 1"

    assert escalate(1) is BounceEscalationOutcome.REFUSED
    assert escalate(2) is BounceEscalationOutcome.RECORDED
    facts = world.chunks.facts.load_facts(chunk_id)
    assert facts is not None and facts.latest_epoch() == 2


def test_the_locked_bounce_is_fenced(world: _World) -> None:
    chunk_id = world.chunk()
    world.stop(chunk_id)

    with chunk_unit(hub_store_connections(world.hub.engine), chunk_id) as tx:
        wrote = world.chunks.escalations.record_bounce(
            chunk_id,
            epoch=1,
            admission=EpochAdmission.ABOVE,
            terminal=_terminal(world, tx, chunk_id),
            cause="poll-timeout",
            envelope="{}",
            at=world.hub.clock.now(),
            transaction=tx,
        )

    assert wrote is False
    assert world.count(s.chunk_bounces) == 0


# --- landing ----------------------------------------------------------------------------------------------------------


def test_a_landing_on_a_flow_writes_its_five_rows_once(world: _World) -> None:
    chunk_id = world.chunk()
    submission = world.submit(chunk_id, _MAIN)
    landing = FlowLanding.of(
        submission.flows[0], submission, project_id="prj_default", node_name="deliver", revision="m1"
    )

    def record() -> LandingWrite:
        with chunk_unit(hub_store_connections(world.hub.engine), landing.chunk_id) as unit:
            return world.flows.record_landing(
                landing,
                close_decision=decide_close_enqueue([WorkRef("default", "12")], lambda _: True),
                node_id=_NODE,
                node_name="deliver",
                epoch=0,
                admission=EpochAdmission.AT_OR_ABOVE,
                terminal=False,
                repo="acme/widget",
                revision="m1",
                at=world.hub.clock.now(),
                transaction=unit,
            )

    counts = (s.artifacts, s.delivery_repo_landed, s.close_intents, s.flow_facts, s.event_log)
    before = [world.count(t) for t in counts]
    first = record()
    after_once = [world.count(t) for t in counts]
    replay = record()

    assert first.written == (
        FlowFactWritten(_flow_id(submission), FlowChangeKind.LANDED, submission.submission_id, chunk_id),
    ), "a landing reports its one landed fact"
    assert replay.written == ()

    assert [a - b for a, b in zip(after_once, before, strict=True)] == [1, 1, 1, 1, 1]
    assert [world.count(t) for t in counts] == after_once
    landed = [f for f in world.flows.facts_of(submission.submission_id) if f.kind == "landed"]
    assert [(f.flow_id, f.revision) for f in landed] == [(submission.flows[0].flow_id, "m1")]
    with world.hub.engine.connect() as conn:
        kind, detail = conn.execute(hub_scoped(select(s.event_log.c.kind, s.event_log.c.detail))).one()
    assert kind == "flow-landed"
    assert json.loads(detail) == {
        "flow_id": submission.flows[0].flow_id,
        "resource": "repo:re_a/main",
        "repository_id": "re_a",
        "branch": "main",
        "revision": "m1",
        "chunk_id": chunk_id,
        "project_id": "prj_default",
        "members": [{"chunk_id": chunk_id, "project_id": "prj_default"}],
    }


# --- levers -----------------------------------------------------------------------------------------------------------


def test_a_restart_withdraws_a_waiting_submission_and_leaves_a_mid_turn_one_to_its_turn(world: _World) -> None:
    waiting = world.submit(world.chunk("12"), _MAIN)
    turning = world.submit(world.chunk("13"), _OTHER)
    assert world.take(turning) is not None

    reported: list[tuple[FlowFactWritten, ...]] = []
    for submission in (waiting, turning):
        with chunk_unit(hub_store_connections(world.hub.engine), submission.chunk_id) as tx:
            open_submissions = world.flows.open_flow_submissions(submission.chunk_id, transaction=tx)
            written = world.chunks.movement.record_restart(
                submission.chunk_id,
                from_node_id=_NODE,
                to_node_id=_NODE,
                by="operator",
                at=world.hub.clock.now(),
                waiting=pick_waiting(open_submissions),
                transaction=tx,
                starts_next=False,
            )
        reported.append(written.withdrawn)

    assert reported == [
        (
            FlowFactWritten(
                _flow_id(waiting), FlowChangeKind.WITHDRAWN, waiting.submission_id, waiting.chunk_id, "restarted"
            ),
        ),
        (),
    ]
    assert world.closed(waiting) == "restarted"
    assert world.closed(turning) is None


def test_a_chunks_open_submissions_answer_whether_each_has_a_turn_open(world: _World) -> None:
    chunk_id = world.chunk("12")
    waiting = world.submit(chunk_id, _MAIN)
    with chunk_unit(hub_store_connections(world.hub.engine), chunk_id) as tx:
        before = world.flows.open_flow_submissions(chunk_id, transaction=tx)
    assert world.take(waiting) is not None

    assert before == (OpenSubmission(submission_id=waiting.submission_id, turn_open=False),)
    assert world.flows.open_flow_submissions(chunk_id) == (
        OpenSubmission(submission_id=waiting.submission_id, turn_open=True),
    )


def test_a_lever_closes_exactly_the_submissions_it_names(world: _World) -> None:
    """The write judges no turn: it closes a named submission even mid-turn, and leaves an unnamed waiting one."""
    named = world.submit(world.chunk("12"), _MAIN)
    unnamed = world.submit(world.chunk("13"), _OTHER)
    assert world.take(named) is not None

    for submission, names in ((named, [named.submission_id]), (unnamed, [])):
        with chunk_unit(hub_store_connections(world.hub.engine), submission.chunk_id) as tx:
            world.chunks.lifecycle.record_stop(
                submission.chunk_id,
                by="operator",
                at=world.hub.clock.now(),
                waiting=names,
                transaction=tx,
            )

    assert world.closed(named) == "stopped"
    assert world.closed(unnamed) is None


def test_a_visits_standing_counts_the_open_arrivals_ahead_of_it(world: _World) -> None:
    first = world.submit(world.chunk("12"), _MAIN)
    second = world.submit(world.chunk("13"), _MAIN, _OTHER)
    assert world.take(first) is not None

    standing = world.flows.visit_standing(second.chunk_id, node_id=_NODE, epoch=0)
    first_standing = world.flows.visit_standing(first.chunk_id, node_id=_NODE, epoch=0)

    assert standing is not None and standing.turning is False
    assert dict(zip((f.resource for f in second.flows), standing.ahead, strict=True)) == {
        _MAIN.resource: 1,
        _OTHER.resource: 0,
    }
    assert first_standing is not None and first_standing.turning is True


@pytest.mark.parametrize(("outcome", "closure"), [("failure", None), ("landed", None), ("landed", "superseded")])
def test_a_fenced_turn_whose_answer_closed_nothing_has_no_verdict_on_any_read(
    world: _World, outcome: str, closure: str | None
) -> None:
    submission = world.submit(world.chunk(), _MAIN)
    turn_id = world.take(submission)
    assert turn_id is not None
    with chunk_unit(hub_store_connections(world.hub.engine), submission.chunk_id) as tx:
        world.flows.end_turn(
            turn_id,
            outcome=outcome,
            closure=closure,
            event=None,
            at=world.hub.clock.now(),
            transaction=tx,
        )

    flow_id = _flow_id(submission)
    [ended] = [f for f in world.flows.record_page(flow_id, before=None, limit=10) if f.kind == "turn-ended"]
    [recorded] = [
        f for f in world.flows.chunk_records([submission.chunk_id])[submission.chunk_id] if f.kind == "turn-ended"
    ]
    overview = world.flows.flow_overview(flow_id)

    assert (ended.outcome, ended.verdict(), recorded.verdict()) == (outcome, None, None)
    assert overview is not None and overview.last_verdict is None


def test_a_turn_whose_answer_closed_its_submission_reads_its_verdict_on_every_read(world: _World) -> None:
    submission = world.submit(world.chunk(), _MAIN)
    turn_id = world.take(submission)
    assert turn_id is not None
    with chunk_unit(hub_store_connections(world.hub.engine), submission.chunk_id) as tx:
        world.flows.end_turn(
            turn_id,
            outcome="failure",
            closure="failure",
            event=None,
            at=world.hub.clock.now(),
            transaction=tx,
        )

    flow_id = _flow_id(submission)
    [ended] = [f for f in world.flows.record_page(flow_id, before=None, limit=10) if f.kind == "turn-ended"]
    [recorded] = [
        f for f in world.flows.chunk_records([submission.chunk_id])[submission.chunk_id] if f.kind == "turn-ended"
    ]
    overview = world.flows.flow_overview(flow_id)

    assert (ended.verdict(), recorded.verdict()) == ("bounced", "bounced")
    assert overview is not None and overview.last_verdict is not None
    assert overview.last_verdict.verdict() == "bounced"


def test_a_visit_resubmitted_after_a_partial_landing_reads_one_verdict_per_flow_its_generations_closed(
    world: _World,
) -> None:
    """Generation 0 lands ``_MAIN`` and is superseded; generation 1 holds only the repository still unlanded —
    reconcile's held resources leave out a landed one — and lands it. No flow carries a landed turn without its
    landed fact, and each flow's last verdict is its own generation's."""
    chunk_id = world.chunk()
    first = world.submit(chunk_id, _MAIN, _OTHER)
    main, other = first.flows
    turn = world.take(first)
    assert turn is not None
    with chunk_unit(hub_store_connections(world.hub.engine), chunk_id) as tx:
        world.flows.record_landing(
            FlowLanding.of(main, first, project_id="prj_default", node_name="deliver", revision="m1"),
            close_decision=decide_close_enqueue([WorkRef("default", "12")], lambda _: True),
            node_id=_NODE,
            node_name="deliver",
            epoch=0,
            admission=EpochAdmission.AT_OR_ABOVE,
            terminal=False,
            repo="acme/widget",
            revision="m1",
            at=world.hub.clock.now(),
            transaction=tx,
        )
    with chunk_unit(hub_store_connections(world.hub.engine), chunk_id) as tx:
        world.flows.end_turn(
            turn,
            outcome="superseded",
            closure="superseded",
            event=None,
            at=world.hub.clock.now(),
            transaction=tx,
        )

    second = world.submit(chunk_id, _OTHER, generation=1)
    turn = world.take(second)
    assert turn is not None
    with chunk_unit(hub_store_connections(world.hub.engine), chunk_id) as tx:
        world.flows.record_landing(
            FlowLanding.of(second.flows[0], second, project_id="prj_default", node_name="deliver", revision="o1"),
            close_decision=decide_close_enqueue([WorkRef("default", "12")], lambda _: True),
            node_id=_NODE,
            node_name="deliver",
            epoch=0,
            admission=EpochAdmission.AT_OR_ABOVE,
            terminal=False,
            repo="acme/other",
            revision="o1",
            at=world.hub.clock.now(),
            transaction=tx,
        )
    with chunk_unit(hub_store_connections(world.hub.engine), chunk_id) as tx:
        world.flows.end_turn(
            turn,
            outcome="landed",
            closure="landed",
            event=None,
            at=world.hub.clock.now(),
            transaction=tx,
        )

    record = world.flows.chunk_records([chunk_id])[chunk_id]

    def ended(flow_id: str) -> list[tuple[str, str | None, str | None]]:
        return [
            (f.submission_id, f.outcome, f.verdict()) for f in record if f.flow_id == flow_id and f.kind == "turn-ended"
        ]

    def landed(flow_id: str) -> list[str]:
        return [f.submission_id for f in record if f.flow_id == flow_id and f.kind == "landed"]

    assert ended(main.flow_id) == [(first.submission_id, "superseded", None)]
    assert landed(main.flow_id) == [first.submission_id]
    assert ended(other.flow_id) == [
        (first.submission_id, "superseded", None),
        (second.submission_id, "landed", "landed"),
    ]
    assert landed(other.flow_id) == [second.submission_id]
    main_overview, other_overview = world.flows.flow_overview(main.flow_id), world.flows.flow_overview(other.flow_id)
    assert main_overview is not None and main_overview.last_verdict is None
    assert other_overview is not None and other_overview.last_verdict is not None
    assert (other_overview.last_verdict.submission_id, other_overview.last_verdict.verdict()) == (
        second.submission_id,
        "landed",
    )
