"""Flows — each branch's delivery line, and the visits standing in it.

A flow is one branch a hub node lands on, named by its resource ``repo:<repository_id>/<branch>``. A visit to a hub node
that names an action is submitted to the flows of the branches it lands on, in the tenant's arrival order, and closed
once it leaves the node. Whether a submission is open, or a flow busy, is derived from the rows
(``bzh:facts-not-status``), never stored."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from types import MappingProxyType
from typing import Literal, assert_never, get_args

from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.event_log import EventLogKind
from winter_fleet.foundation.flow_outcomes import FlowOutcome
from winter_fleet.foundation.flow_place_state import FlowPlaceState
from winter_fleet.foundation.flow_verdict import FlowVerdict
from winter_fleet.foundation.hub_event_types import FlowChangeKind
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.foundation.landing_policy import LandingPolicy
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.chunk.flow_writes import FlowFactWritten
from winter_fleet.hub.domain.chunk.model import BounceFact, ChunkFacts, HubNodePollFact
from winter_fleet.hub.domain.config.landing_policies import DEFAULT_LANDING_POLICY
from winter_fleet.hub.domain.config.repositories import ConfiguredRepository, RepositoryResolution
from winter_fleet.hub.domain.delivery.node_defaults import HubNodeDefaults
from winter_fleet.hub.domain.graph.actions import LANDED, RESERVED_WAITS, REWORK_ANSWERS, ActionSpec
from winter_fleet.hub.domain.graph.model import Node
from winter_fleet.hub.domain.kernel.locks import LockKey, LockNamespace

#: Why a submission left its flows: the lever that ended its chunk, or any other move off the visit.
type Withdrawal = Literal["stopped", "restarted", "completed", "superseded"]
#: The outcome of a turn that ended without its pass's answer.
TURN_INTERRUPTED = FlowOutcome.INTERRUPTED.value
#: The outcome of a turn its driver ended at the pass's deadline or the build's bound, routing nothing.
TURN_CUT_OFF = FlowOutcome.CUT_OFF.value
#: The outcome of a turn that handed its chunk to a person — never a verdict.
TURN_ESCALATED = FlowOutcome.ESCALATED.value
#: The outcome of a turn that found its visit's resources moved under it, or its visit already left.
TURN_SUPERSEDED = FlowOutcome.SUPERSEDED.value
#: The longest a tenant's full reconcile is ever skipped, whatever its change probe says.
RECONCILE_FLOOR = timedelta(minutes=1)
#: The statuses in which a person holds a chunk: a visit they hold at a later epoch keeps its place.
_HELD_BY_A_PERSON = frozenset({ChunkStatus.NEEDS_HUMAN, ChunkStatus.PAUSED})


@domain_model
@dataclass(frozen=True)
class FlowResource:
    """The branch a visit lands on: a repository record and the branch of it."""

    repository_id: str
    branch: str

    @property
    def resource(self) -> str:
        return f"repo:{self.repository_id}/{self.branch}"


@domain_model
@dataclass(frozen=True)
class Flow:
    """One branch's delivery line, made by the first submission to its resource."""

    flow_id: str
    repository_id: str
    branch: str
    created_at: datetime

    @property
    def resource(self) -> str:
        return FlowResource(self.repository_id, self.branch).resource


@domain_model
@dataclass(frozen=True)
class Submission:
    """One hub-node visit's place in the flows it holds — none for a visit that holds nothing.
    ``closed`` is the closure's outcome, ``None`` while the submission is open; ``landed`` names the flows it already
    landed on, which it keeps holding until its verdict, and ``no_code`` those whose repository was resolved as needing
    no code."""

    submission_id: str
    chunk_id: str
    node_id: str
    epoch: int
    generation: int
    arrival: int
    submitted_at: datetime
    flows: tuple[Flow, ...]
    closed: str | None = None
    landed: frozenset[str] = frozenset()
    no_code: frozenset[str] = frozenset()


@domain_model
@dataclass(frozen=True)
class SubmissionClosure:
    """How a submission left its flows: a verdict's choice or a :data:`Withdrawal`, and when."""

    outcome: str
    closed_at: datetime


@domain_model
@dataclass(frozen=True)
class SubmissionRecord:
    """One submission of a chunk's visit as a reader sees it. ``closure`` is ``None``
    while the submission is open."""

    submission_id: str
    node_id: str
    epoch: int
    generation: int
    arrival: int
    submitted_at: datetime
    closure: SubmissionClosure | None
    flow_ids: tuple[str, ...] = ()
    terms: tuple[LandingTerms, ...] = ()


@domain_model
@dataclass(frozen=True)
class Turn:
    """One turn a submission takes; open while ``ended_at`` is ``None``."""

    turn_id: str
    submission_id: str
    started_at: datetime
    ended_at: datetime | None = None
    outcome: str | None = None


@domain_model
@dataclass(frozen=True)
class FlowFact:
    """One entry in a flow's append-only record; ``id`` orders the record, newest highest."""

    id: int
    flow_id: str
    submission_id: str
    chunk_id: str
    kind: FlowChangeKind
    at: datetime
    outcome: str | None = None
    revision: str | None = None
    #: The outcome its submission was closed under, ``None`` while it is open or when read without its closure.
    closure: str | None = None

    def verdict(self) -> FlowVerdict | None:
        """A ``turn-ended`` fact's verdict on its submission — only when the turn's answer closed it
        (:func:`closed_by_answer`): ``landed`` for the landing's success, ``bounced`` for any other answer; ``None`` for
        a turn that judged nothing, one fenced so its answer closed nothing, and every other kind."""
        if self.kind != "turn-ended" or not closed_by_answer(self.outcome, self.closure):
            return None
        return FlowVerdict.LANDED if self.outcome == LANDED else FlowVerdict.BOUNCED

    def is_wait(self) -> bool:
        """Whether this is a ``turn-ended`` fact whose turn only waited — its outcome one of the reserved waits."""
        return self.kind == "turn-ended" and self.outcome in RESERVED_WAITS

    def is_rework(self) -> bool:
        """Whether this is a ``turn-ended`` fact that sent its submission back as routine rework rather than as a
        failure: its outcome one of :data:`REWORK_ANSWERS`, and the answer closed its submission
        (:func:`closed_by_answer`) — a fenced turn routed nothing back."""
        return (
            self.kind == "turn-ended"
            and self.outcome in REWORK_ANSWERS
            and closed_by_answer(self.outcome, self.closure)
        )


@domain_model
@dataclass(frozen=True)
class FlowOverview:
    """A flow with the newest of its record: its newest fact's instant, its last verdict — the newest ``turn-ended``
    fact whose outcome closed its submission and is not one of :data:`NOT_VERDICTS` — and its last landing, each
    ``None`` while the record holds none."""

    flow: Flow
    newest_at: datetime | None = None
    last_verdict: FlowFact | None = None
    last_landing: FlowFact | None = None

    def is_active(self, *, in_line: bool, since: datetime) -> bool:
        """Whether a board shows the flow: a submission is open on it, or its record moved at or after ``since``."""
        return in_line or (self.newest_at is not None and self.newest_at >= since)


@domain_model
@dataclass(frozen=True)
class TurnEvent:
    """The event a turn's end records in the transaction that ends it, about the turn's chunk at its node."""

    kind: EventLogKind
    chunk_id: str | None
    node_name: str | None
    message: str
    detail: Mapping[str, object]


@domain_model
@dataclass(frozen=True)
class FlowLanding:
    """A merge a turn recorded, as its flow's record says it: the ``landed`` fact on ``flow`` for ``submission_id``
    and ``chunk_id``, and ``event``, the ``flow-landed`` row written beside it."""

    flow: Flow
    submission_id: str
    chunk_id: str
    event: TurnEvent

    @classmethod
    def of(
        cls, flow: Flow, submission: Submission, *, project_id: str | None, node_name: str, revision: str
    ) -> FlowLanding:
        """The landing of ``submission``'s chunk on ``flow`` at ``revision``. ``members`` lists every chunk the landing
        carried — one, until a landing carries several."""
        chunk_id = submission.chunk_id
        return cls(
            flow=flow,
            submission_id=submission.submission_id,
            chunk_id=chunk_id,
            event=TurnEvent(
                kind="flow-landed",
                chunk_id=chunk_id,
                node_name=node_name,
                message=f"landed on {flow.branch} at {revision}",
                detail={
                    "flow_id": flow.flow_id,
                    "resource": flow.resource,
                    "repository_id": flow.repository_id,
                    "branch": flow.branch,
                    "revision": revision,
                    "chunk_id": chunk_id,
                    "project_id": project_id,
                    "members": [{"chunk_id": chunk_id, "project_id": project_id}],
                },
            ),
        )


@domain_model
@dataclass(frozen=True)
class LandingWrite:
    """What recording a turn's merge did: whether the fence would have refused it, the ``flow-landed`` event row
    it wrote — ``None`` for a replay that found the marker written — the ``landed`` fact it wrote, none on a
    replay, and the ids of the ``work-item-close-skipped`` event rows it wrote."""

    refused: bool
    event_id: int | None
    written: tuple[FlowFactWritten, ...] = ()
    close_skipped: tuple[int, ...] = ()


@domain_model
@dataclass(frozen=True)
class LandingTerms:
    """What one repository a visit holds lands by, taken at the visit's first turn and kept for the visit: its policy,
    its park timeout, its no-CI terms, and its position in the project's landing order — ``None`` when unranked.
    ``landing_policy`` is the stored name, read open."""

    repository_id: str
    landing_policy: str
    park_timeout_hours: int | None = None
    landing_position: float | None = None
    allow_no_ci: bool = False
    no_ci_grace_seconds: int | None = None

    @classmethod
    def candidate(
        cls, repository_id: str, record: ConfiguredRepository | None, *, position: float | None
    ) -> LandingTerms:
        """The terms ``repository_id`` would take now: its record's policy and timeout, the default policy for a
        repository with no record, and ``position`` in its project's order."""
        if record is None:
            return cls(repository_id, str(DEFAULT_LANDING_POLICY), None, position)
        fields = record.fields
        return cls(
            repository_id,
            str(fields.landing_policy),
            fields.park_timeout_hours,
            position,
            fields.allow_no_ci,
            fields.no_ci_grace_seconds,
        )


@domain_model
@dataclass(frozen=True)
class AdmittedTurn:
    """A turn the tick started, and the submission it is a turn of."""

    turn: Turn
    submission: Submission

    @property
    def written(self) -> tuple[FlowFactWritten, ...]:
        """The ``turn-started`` fact the turn's start wrote on each flow its submission holds."""
        return written_on(self.submission, kind=FlowChangeKind.TURN_STARTED)


def written_on(
    submission: Submission, *, kind: FlowChangeKind, outcome: str | None = None
) -> tuple[FlowFactWritten, ...]:
    """The fact of ``kind`` a write appends on each flow ``submission`` holds."""
    return FlowFactWritten.each(
        (flow.flow_id for flow in submission.flows),
        kind=kind,
        submission_id=submission.submission_id,
        chunk_id=submission.chunk_id,
        outcome=outcome,
    )


#: The turn outcomes and withdrawals that are never a verdict on a submission.
NOT_VERDICTS = frozenset(
    {
        TURN_INTERRUPTED,
        TURN_CUT_OFF,
        TURN_ESCALATED,
        *RESERVED_WAITS,
        *get_args(Withdrawal.__value__),
    }
)


def closed_by_verdict(closure: str | None) -> bool:
    """Whether a submission was closed by a turn's answer — a verdict that routed it on — rather than left open, or
    withdrawn by a lever or a move off its visit (:data:`NOT_VERDICTS`)."""
    return closure is not None and closure not in NOT_VERDICTS


def closed_by_answer(outcome: str | None, closure: str | None) -> bool:
    """Whether a turn's ``outcome`` judged its submission: the answer the submission was closed under
    (:func:`closed_by_verdict`). A turn fenced off its routing answers without closing, and judges nothing — the one
    rule a fact's verdict and rework, and a flow's last verdict, each read."""
    return outcome is not None and closed_by_verdict(closure) and closure == outcome


def bounce_withdrew(bounce: BounceFact, submissions: Sequence[SubmissionRecord]) -> bool:
    """Whether the turn that bounced routed its chunk back and withdrew its submission: a bounce is written at its
    visit's epoch plus one, in the transaction that ends the visit's turn and, when it routes, closes the visit's
    submission under the answer it routed — the bounce's cause, or ``failure`` for a ``poll-timeout`` kick-back. A
    bounce that crossed its cap escalated instead, one fenced off its routing closed nothing, and one no turn owned
    has no submission."""
    return any(
        sub.epoch == bounce.epoch - 1 and closed_by_verdict(sub.closure.outcome if sub.closure is not None else None)
        for sub in submissions
    )


def bounce_is_rework(bounce: BounceFact, submissions: Sequence[SubmissionRecord]) -> bool:
    """Whether a bounce sent its chunk back as routine rework rather than as a failure: its cause one of
    :data:`REWORK_ANSWERS`, and its turn routed it back (:func:`bounce_withdrew`) — one past its cap escalated to a
    person instead."""
    return bounce.cause in REWORK_ANSWERS and bounce_withdrew(bounce, submissions)


def stamp_terms(
    resolution: RepositoryResolution,
    terms: Mapping[str, LandingTerms],
    positions: Mapping[str, float | None] = MappingProxyType({}),
) -> RepositoryResolution:
    """``resolution`` with each target's policy and landing position the ones the visit's terms hold for its record; a
    target with no terms keeps its record's policy and takes its position from ``positions``, the project's order
    as read now."""
    return replace(
        resolution,
        targets=tuple(
            replace(
                target,
                landing_policy=LandingPolicy(taken.landing_policy),
                landing_position=taken.landing_position,
                park_timeout_hours=taken.park_timeout_hours,
                allow_no_ci=taken.allow_no_ci,
                no_ci_grace_seconds=taken.no_ci_grace_seconds,
            )
            if (taken := terms.get(target.record)) is not None
            else replace(target, landing_position=positions.get(target.record))
            for target in resolution.targets
        ),
    )


def is_stuck(outcomes: Sequence[str], after: int) -> bool:
    """Whether a visit whose ended turns answered ``outcomes``, newest first, is stuck: its ``after`` newest turns not
    ``interrupted`` all ended ``cut-off``. An interrupted turn neither counts nor resets the run."""
    counted = [outcome for outcome in outcomes if outcome != TURN_INTERRUPTED][:after]
    return len(counted) == after and all(outcome == TURN_CUT_OFF for outcome in counted)


def resources_moved(held: Sequence[FlowResource], resolved: Sequence[FlowResource], submitted: Sequence[str]) -> bool:
    """Whether a visit's resources moved under its submission: a resource still to land (``held``) it does not hold,
    or one it holds (``submitted``) the visit no longer resolves to (``resolved``, landed or not). A repository landed
    earlier in the visit keeps its flow until the verdict."""
    holds = set(submitted)
    return not {r.resource for r in held} <= holds or not holds <= {r.resource for r in resolved}


@domain_model
@dataclass(frozen=True)
class VisitStanding:
    """Where one visit's newest submission stands: ``turning`` while it has an open turn, and ``ahead`` the number of
    open submissions that arrived before it on each flow it holds, in ``submission.flows`` order."""

    submission: Submission
    turning: bool
    ahead: tuple[int, ...]


def flow_lock(flow: Flow) -> LockKey:
    """The keyed lock on ``flow`` (``bzh:transaction-graduation``), keyed by its resource: a unit that closes a
    submission or takes its turn declares one per flow the submission holds."""
    return LockKey(LockNamespace.FLOW, flow.resource)


@domain_model
@dataclass(frozen=True)
class QueueStanding:
    """One submission as its flows' queue stands, re-read inside the unit that closes it or takes its turn:
    ``turning`` while it has an open turn, ``busy`` while any flow it holds has an open turn — of any submission
    holding it, open or closed — and ``ahead`` the open submissions that arrived before it on those flows."""

    submission: Submission
    turning: bool
    busy: bool
    ahead: frozenset[str]

    def locks(self) -> frozenset[LockKey]:
        """The flow keys a unit acting on this submission must hold."""
        return frozenset(flow_lock(flow) for flow in self.submission.flows)

    def may_close(self) -> bool:
        """Whether the submission may be closed now: not while a turn is open, whose end writes the closure."""
        return not self.turning

    def may_take_turn(self, passed_over: frozenset[str]) -> bool:
        """Whether the submission may start a turn now: open, with no open turn of its own, no flow it holds busy, and
        every open submission ahead of it on those flows in ``passed_over`` — the ones the caller judged ineligible.
        A submission holding no flows is judged on its closure and its own turn alone."""
        if self.submission.closed is not None or self.turning:
            return False
        if not self.submission.flows:
            return True
        return not self.busy and self.ahead <= passed_over


@domain_model
@dataclass(frozen=True)
class PollPolicy:
    """A hub command node's pending-poll cadence and give-up bound, and the floor a parked visit's cadence keeps."""

    interval: timedelta
    timeout: timedelta
    park_floor: timedelta

    @classmethod
    def of(cls, node: Node | None, defaults: HubNodeDefaults) -> PollPolicy:
        """The node's own overrides, else the hub's ``defaults`` — all of them for no node."""
        interval = node.poll_interval_seconds if node is not None else None
        timeout = node.poll_timeout_seconds if node is not None else None
        park_floor = node.park_poll_floor_seconds if node is not None else None
        return cls(
            interval=timedelta(seconds=interval) if interval is not None else defaults.poll_interval,
            timeout=timedelta(seconds=timeout) if timeout is not None else defaults.poll_timeout,
            park_floor=defaults.park_poll_floor_of(park_floor),
        )

    def due_at(self, row: HubNodePollFact) -> datetime:
        """When a visit waiting since ``row`` is next due: the later of its interval elapsing and
        the row's own ``next_poll_at``, which only ever postpones. Every reader of due-ness asks here."""
        due = (row.last_polled_at or row.polled_at) + self.interval_for(row.kind)
        return max(due, row.next_poll_at) if row.next_poll_at is not None else due

    def interval_for(self, kind: str) -> timedelta:
        """Parked visits poll no more often than once every :attr:`park_floor`."""
        return max(self.interval, self.park_floor) if kind == "awaiting-merge" else self.interval


def describe_standing(
    facts: ChunkFacts,
    node: Node,
    standing: VisitStanding | None,
    *,
    epoch: int,
    now: datetime,
    flow_name: Callable[[Flow], str],
    defaults: HubNodeDefaults,
) -> str:
    """Where a chunk's visit to ``node`` at ``epoch`` stands, as an operator reads it: held by a person, waiting to be
    submitted, taking its turn, waiting on its next poll — at the node's cadence, else the hub's ``defaults`` — or its
    place on each flow it holds, each named by ``flow_name``."""
    if facts.open_escalation() is not None:
        return "escalated — awaiting a person"
    if facts.status() is not ChunkStatus.DELIVERING:
        return f"{facts.status().value} — takes no turn until it is delivering"
    if standing is None:
        return "waiting to be submitted to its flows"
    names = [flow_name(flow) for flow in standing.submission.flows]
    if standing.turning:
        return f"landing on {', '.join(names)}" if names else "taking its turn"
    polls = facts.hub_node_poll_history(node_id=node.node_id, epoch=epoch)
    due = PollPolicy.of(node, defaults).due_at(polls[-1]) if polls else None
    if due is not None and due > now:
        return f"pending — next poll at {iso_utc(due)}"
    if not names:
        return "next to take its turn"
    return ", ".join(f"{_ordinal(ahead + 1)} on {name}" for name, ahead in zip(names, standing.ahead, strict=True))


def _ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def held_resources(
    resolution: RepositoryResolution, landed: frozenset[str], spec: ActionSpec
) -> tuple[FlowResource, ...]:
    """The flows a visit holds: one per resolved repository still to land, on that record's base branch. A target
    is left out once its ``owner/repo`` is among ``landed`` (``LandedRepos.names``), and an action that does not land
    holds nothing."""
    if not spec.lands:
        return ()
    held: dict[FlowResource, None] = {}
    for repo, target in zip(resolution.qualified, resolution.targets, strict=True):
        if repo not in landed:
            held.setdefault(FlowResource(target.record, target.base_branch))
    return tuple(held)


def _stands_at(facts: ChunkFacts, submission: Submission) -> bool:
    """The chunk's newest movement enters the submission's node."""
    movement = facts.latest_movement()
    return movement is not None and movement.node_id == submission.node_id


def is_current(facts: ChunkFacts, submission: Submission) -> bool:
    """The submission's visit is the chunk's current one: it stands at the node, at the submission's epoch."""
    return facts.visit_is_current(submission.node_id, epoch=submission.epoch)


def may_pass(facts: ChunkFacts, submission: Submission) -> bool:
    """The submission's visit may take a pass: its chunk is ``delivering`` and the visit is its current one."""
    return facts.delivering_at(submission.node_id, epoch=submission.epoch)


def held_by_a_person(facts: ChunkFacts, submission: Submission) -> bool:
    """A person holds the chunk at the submission's node in a later epoch — escalated there, or paused there."""
    return (
        _stands_at(facts, submission)
        and (facts.latest_epoch() or 0) > submission.epoch
        and facts.status() in _HELD_BY_A_PERSON
    )


def withdrawal_for(facts: ChunkFacts, submission: Submission) -> Withdrawal | None:
    """Why ``submission`` leaves its flows, or ``None`` while it keeps its place — its visit current, or a person
    holding its chunk there at a later epoch. ``stopped`` or ``completed`` for a chunk ended by that lever,
    ``restarted`` for one restarted past the visit, ``superseded`` for any other move off it. The only judge of a
    closure's outcome: every writer that withdraws a submission asks here."""
    status = facts.status()
    if status is ChunkStatus.STOPPED:
        return "stopped"
    if status is ChunkStatus.DONE and facts.operator_completed:
        return "completed"
    if is_current(facts, submission) or held_by_a_person(facts, submission):
        return None
    if facts.restarted_past(submission.epoch):
        return "restarted"
    return "superseded"


def last_moved_at(facts: ChunkFacts) -> datetime | None:
    """The newest instant the chunk moved in a way its line converges on: a movement, a stop or completion, an
    escalation, a requeue, or a pause or resume. ``None`` while it has none."""
    instants = [
        *(t.recorded_at for t in facts.transitions),
        *(m.recorded_at for m in facts.migrations),
        *(r.recorded_at for r in facts.restarts),
        *(e.recorded_at for e in facts.escalations),
        *(q.requeued_at for q in facts.requeues),
        *(p.set_at for p in facts.pauses),
        *(at for at in (facts.stopped_at, facts.operator_completed_at) if at is not None),
    ]
    return max(instants, default=None)


@domain_model
@dataclass(frozen=True)
class FlowLine:
    """A tenant's open submissions judged against where their chunks stand: which are eligible, and which are next.
    ``facts`` is each submission's chunk's, by chunk id; ``policies`` each submission's node's poll cadence, by
    submission id; ``turning`` the submissions with an open turn. ``shown`` is the chunks a position counts, ``None``
    for every one; what is eligible or next is judged over them all."""

    submissions: tuple[Submission, ...]
    facts: Mapping[str, ChunkFacts]
    policies: Mapping[str, PollPolicy]
    turning: frozenset[str] = frozenset()
    shown: frozenset[str] | None = None

    def shown_submissions(self) -> tuple[Submission, ...]:
        """The submissions of the chunks a position counts, in arrival order."""
        if self.shown is None:
            return self.submissions
        return tuple(sub for sub in self.submissions if sub.chunk_id in self.shown)

    def eligible(self, submission: Submission, *, now: datetime) -> bool:
        """Its chunk is ``delivering``, its visit is current and has no open turn, and its next poll is due: no
        poll row for the visit, or ``PollPolicy.due_at`` of the newest one has passed."""
        if not may_pass(self.facts[submission.chunk_id], submission):
            return False
        if submission.submission_id in self.turning:
            return False
        due = self._due_at(submission)
        return due is None or due <= now

    def is_next(self, submission: Submission, *, now: datetime) -> bool:
        """It is eligible, and on every flow it holds no eligible submission arrived before it. A visit holding
        nothing is next whenever it is eligible."""
        if not self.eligible(submission, now=now):
            return False
        held = {flow.flow_id for flow in submission.flows}
        return not any(
            other.arrival < submission.arrival
            and held.intersection(flow.flow_id for flow in other.flows)
            and self.eligible(other, now=now)
            for other in self.submissions
        )

    def places(self, *, now: datetime) -> tuple[FlowPlace, ...]:
        """Every place the line's submissions hold, in arrival order, each submission's in ``flows`` order."""
        return tuple(place for submission in self.submissions for place in self.places_of(submission, now=now))

    def places_of(self, submission: Submission, *, now: datetime) -> tuple[FlowPlace, ...]:
        """The submission's place on each flow it holds — one it already landed on included, as it keeps holding that
        until its verdict. Its state is one across its flows: ``landing`` while it has an open turn, ``passed-over``
        while it may not pass, ``polling`` until its next poll is due, ``next`` when :meth:`is_next`, else
        ``waiting``. Its position on a flow is one when landing or next, else one plus the eligible submissions
        :attr:`shown` counts that arrived before it there."""
        state, due = self._state(submission, now=now)
        return tuple(
            FlowPlace(
                submission=submission,
                flow=flow,
                state=state,
                position=1
                if state in (FlowPlaceState.LANDING, FlowPlaceState.NEXT)
                else 1 + self._eligible_ahead(submission, flow, now=now),
                due_at=due,
            )
            for flow in submission.flows
        )

    def unlanded_places_of(self, submission: Submission, *, now: datetime) -> tuple[FlowPlace, ...]:
        """:meth:`places_of` less the flows the submission already landed on or resolved as needing no code: what is
        left for its chunk to land."""
        finished = submission.landed | submission.no_code
        return tuple(place for place in self.places_of(submission, now=now) if place.flow.flow_id not in finished)

    def _state(self, submission: Submission, *, now: datetime) -> tuple[FlowPlaceState, datetime | None]:
        if submission.submission_id in self.turning:
            return FlowPlaceState.LANDING, None
        if not may_pass(self.facts[submission.chunk_id], submission):
            return FlowPlaceState.PASSED_OVER, None
        due = self._due_at(submission)
        if due is not None and due > now:
            poll = self._latest_poll(submission)
            if poll is not None and poll.kind == "awaiting-merge":
                return FlowPlaceState.AWAITING_MERGE, due
            return FlowPlaceState.POLLING, due
        return (FlowPlaceState.NEXT if self.is_next(submission, now=now) else FlowPlaceState.WAITING), None

    def _eligible_ahead(self, submission: Submission, flow: Flow, *, now: datetime) -> int:
        return sum(
            1
            for other in self.shown_submissions()
            if other.arrival < submission.arrival
            and any(held.flow_id == flow.flow_id for held in other.flows)
            and self.eligible(other, now=now)
        )

    def _due_at(self, submission: Submission) -> datetime | None:
        """When the visit's next poll is due, or ``None`` while it has no poll row."""
        poll = self._latest_poll(submission)
        return self.policies[submission.submission_id].due_at(poll) if poll else None

    def _latest_poll(self, submission: Submission) -> HubNodePollFact | None:
        polls = self.facts[submission.chunk_id].hub_node_poll_history(
            node_id=submission.node_id, epoch=submission.epoch
        )
        return polls[-1] if polls else None


@domain_model
@dataclass(frozen=True)
class FlowPlace:
    """One open submission's place on one flow it holds, as :meth:`FlowLine.places_of` judges it; ``due_at`` is when
    its next poll is due while it is ``polling``, else ``None``."""

    submission: Submission
    flow: Flow
    state: FlowPlaceState
    position: int
    due_at: datetime | None = None

    @property
    def in_line(self) -> bool:
        """Whether this place holds a position in its flow's queue: ``next``, ``waiting``, and ``polling`` do;
        ``landing``, ``awaiting-merge``, and ``passed-over`` do not."""
        return _holds_queue_position(self.state)


def _holds_queue_position(state: FlowPlaceState) -> bool:
    """Exhaustive over :class:`FlowPlaceState`, so a new state fails the type check until it is classified."""
    match state:
        case FlowPlaceState.NEXT | FlowPlaceState.WAITING | FlowPlaceState.POLLING:
            return True
        case FlowPlaceState.LANDING | FlowPlaceState.AWAITING_MERGE | FlowPlaceState.PASSED_OVER:
            return False
        case _ as unreachable:
            assert_never(unreachable)
