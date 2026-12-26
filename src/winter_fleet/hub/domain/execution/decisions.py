"""Human-gate domain rules — decisions and requeue closure.

Both services hold the **write** seams their writes land on (``bzh:controller-read-only``)
and stamp time from the injected clock: :class:`DecisionService` gates a runner-configured
node and resolves first-write-wins; :class:`RequeueService` closes an escalation, reopening a human gate.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.ids import Id, IdPrefix
from winter_fleet.foundation.node_steps import ApplyOutcome
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.accountability.model import Actor, Subject, act_by, chunk_act, person_of
from winter_fleet.hub.domain.accountability.ports import IWriteActRepository
from winter_fleet.hub.domain.artifact.model import StoredArtifact
from winter_fleet.hub.domain.chunk.errors import ChunkNotFound
from winter_fleet.hub.domain.chunk.event_log import EventLogService, close_skipped_events
from winter_fleet.hub.domain.chunk.model import (
    Chunk,
    ChunkFacts,
    ChunkVerb,
    DecisionCheck,
    GateDecision,
    RouteReleaseCause,
    decide_close_enqueue,
    person_note,
)
from winter_fleet.hub.domain.chunk.ports.decisions import IWriteChunkDecisionsRepository
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.fence import Claimant, EpochAdmission, FenceRefusal
from winter_fleet.hub.domain.chunk.ports.movement import IWriteChunkMovementRepository
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.chunk.ports.route import IWriteChunkRouteRepository
from winter_fleet.hub.domain.execution.auth.commit_pointer import CommitPointerPolicy
from winter_fleet.hub.domain.execution.auth.produces import PRODUCES_WARN, Produces
from winter_fleet.hub.domain.execution.auth.route import ROUTE_TOKEN_WARN, RouteToken
from winter_fleet.hub.domain.execution.completion import (
    CompletionRefused,
    competing_gate,
    decision_choices,
    gate_refusal,
    refuse_hub_executed,
    refuse_incoherent_attempt,
    refuse_unconsumed_gate,
    stored_artifacts,
)
from winter_fleet.hub.domain.execution.gate_arrival import open_graph_gate_on_arrival
from winter_fleet.hub.domain.execution.submissions import CompletionArtifact, GateSubmission
from winter_fleet.hub.domain.graph.model import Graph, IReadGraphRepository, Node
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions, LockedTransaction, Transaction
from winter_fleet.hub.domain.runners.registration import RetiredRunnerGuard


@domain_model
@dataclass(frozen=True)
class DecisionSubmitResult:
    """:meth:`DecisionService.submit`'s own return — what the submission produced and its
    detail, plus the identity of the durable fact this call just wrote. ``decision_id``
    is set only on a fresh ``decisions`` row, never on a failure or an idempotent
    replay."""

    outcome: ApplyOutcome
    detail: str
    decision_id: str | None = None

    @classmethod
    def failure(cls, detail: str) -> DecisionSubmitResult:
        return cls(outcome=ApplyOutcome.FAILURE, detail=detail)

    @classmethod
    def parked(cls, gate_node: Node, decision_id: str | None = None) -> DecisionSubmitResult:
        return cls(
            outcome=ApplyOutcome.PARKED_AT_GATE, detail=f"parked at gate `{gate_node.name}`", decision_id=decision_id
        )


@domain_model
@dataclass(frozen=True)
class ResolutionResult:
    """The outcome of a resolution attempt (first-write-wins)."""

    resolved: bool  # True on the winning write; False when already resolved
    choice: str
    resolved_by: str


def lost_to(decision: GateDecision) -> ResolutionResult | None:
    """The losing result a resolution of ``decision`` meets once it is already resolved, naming the
    winning choice and resolver; ``None`` while it is unresolved."""
    if decision.resolved_choice is None:
        return None
    return ResolutionResult(resolved=False, choice=decision.resolved_choice, resolved_by=decision.resolved_by or "")


class NotEscalated(Exception):
    """A requeue targeted a chunk that is not ``needs_human`` — nothing to supersede
    (:attr:`ChunkVerb.REQUEUE`)."""


class DecisionService:
    """Open runner-config gate decisions and resolve them."""

    def __init__(
        self,
        *,
        facts: IReadChunkFactsRepository,
        route: IWriteChunkRouteRepository,
        decisions: IWriteChunkDecisionsRepository,
        transactions: IHubTransactions,
        retired: RetiredRunnerGuard,
        clock: IClock,
        closer_available: Callable[[str], bool],
        acts: IWriteActRepository,
        events: EventLogService,
    ) -> None:
        self._facts = facts
        self._route = route
        self._decisions = decisions
        self._events = events
        self._acts = acts
        self._transactions = transactions
        self._retired = retired
        self._clock = clock
        self._closer_available = closer_available

    def submit(
        self,
        chunk: Chunk,
        graph: Graph,
        submission: GateSubmission,
        *,
        route_token_mode: str = ROUTE_TOKEN_WARN,
        produces_mode: str = PRODUCES_WARN,
    ) -> DecisionSubmitResult:
        """Runner-config gate: park the chunk on a decision instead of transitioning. A retired submitting
        runner is refused with :class:`~winter_fleet.hub.domain.runners.registration.RunnerRetired` first. Past
        the exact ``(chunk, node, epoch)`` replay, a node visit already holding an unconsumed decision
        refuses the submission, appending nothing — decided again under the chunk's lock.

        Order is behavior."""
        self._retired.refuse_if_retired(submission.runner_id, action="decision")
        try:
            node = gate_refusal(graph, submission.from_node_id)
        except CompletionRefused as refused:
            return DecisionSubmitResult.failure(refused.detail)

        facts = self._facts.load_facts(chunk.chunk_id)
        if facts is None:
            return DecisionSubmitResult.failure(f"unknown chunk {chunk.chunk_id}")

        # Route-token authorization: ahead of the idempotent-replay probe and
        # the epoch fence, so a post-release zombie's replayed decision is rejected too.
        route = self._route.route_of(chunk.chunk_id)
        detail = RouteToken(
            facts=facts,
            presented=submission.route_token,
            submission_runner_id=submission.runner_id,
            route_runner_id=route.runner_id if route is not None else None,
        ).rejection(mode=route_token_mode)
        if detail is not None:
            return DecisionSubmitResult.failure(detail)

        # Idempotent replay: a decision already recorded at this (node, epoch) — a
        # lost-ack re-submission — returns the parked outcome without a second row.
        if self._decisions.find_decision(chunk.chunk_id, node_id=node.node_id, epoch=submission.epoch) is not None:
            return DecisionSubmitResult.parked(node)

        try:
            refuse_hub_executed(node)
            refuse_incoherent_attempt(facts, graph, from_node=node, epoch=submission.epoch)
            self._refuse_competing_gate(facts, node, epoch=submission.epoch)
            # The step's artifacts land here, so the commit-pointer and produces backstops run.
            for rejection in (
                CommitPointerPolicy(submission.artifacts).rejection(),
                Produces(node, submission.artifacts).rejection(mode=produces_mode),
            ):
                if rejection is not None:
                    raise CompletionRefused(rejection)
        except CompletionRefused as refused:
            return DecisionSubmitResult.failure(refused.detail)

        decision_id = Id.mint(IdPrefix.DECISION, self._clock).value
        artifact_ids = [Id.mint(IdPrefix.ARTIFACT, self._clock).value for _ in submission.artifacts]
        artifact_rows = self._artifact_rows(chunk, node, submission.epoch, submission.artifacts, artifact_ids)
        with self._transactions.begin() as unit:
            transaction = unit.lock_chunks([chunk.chunk_id])
            locked = self._facts.load_facts(chunk.chunk_id, transaction=transaction)
            if locked is None:
                return DecisionSubmitResult.failure(f"unknown chunk {chunk.chunk_id}")
            try:
                refuse_incoherent_attempt(locked, graph, from_node=node, epoch=submission.epoch)
                self._refuse_competing_gate(locked, node, epoch=submission.epoch, transaction=transaction)
            except CompletionRefused as refused:
                return DecisionSubmitResult.failure(refused.detail)
            # A duplicate that landed since the probe above replays, whatever closed its decision since.
            if locked.decided_at(node.node_id, epoch=submission.epoch):
                return DecisionSubmitResult.parked(node)
            recorded = self._decisions.record_decision(
                decision_id=decision_id,
                chunk_id=chunk.chunk_id,
                node_id=node.node_id,
                node_name=node.name,
                epoch=submission.epoch,
                admission=EpochAdmission.CURRENT,
                terminal=ChunkFacts.terminal_verdict(locked),
                claimant=Claimant(submission.runner_id, submission.lease_id),
                choices=decision_choices(node),
                check_results=[DecisionCheck(command=c.command, passed=c.passed) for c in submission.check_results],
                at=self._clock.now(),
                artifacts=artifact_rows,
                imposed_by_runner_id=submission.runner_id,
                close_decision=decide_close_enqueue(chunk.work_refs, self._closer_available),
                transaction=transaction,
            )
        if isinstance(recorded, FenceRefusal):
            return DecisionSubmitResult.failure(recorded.detail)
        self._events.publish(*close_skipped_events(recorded.close_skipped, chunk=chunk))
        # Not written — a racing duplicate already opened this decision: the lost-ack replay.
        return DecisionSubmitResult.parked(node, decision_id if recorded.wrote else None)

    def _refuse_competing_gate(
        self, facts: ChunkFacts, node: Node, *, epoch: int, transaction: Transaction | None = None
    ) -> None:
        """Refuse a fresh gate while the node's current visit already holds an unconsumed decision
        (:func:`visit_gate`), read in ``transaction`` when given — whichever claim or lease opened it.
        One at this very ``epoch`` is a racing duplicate of this submission, left for the record's own
        replay answer."""
        if (gate := competing_gate(facts, node, epoch=epoch)) is not None:
            refuse_unconsumed_gate(node, self._decisions.get_decision(gate.decision_id, transaction=transaction))

    @staticmethod
    def _artifact_rows(
        chunk: Chunk, node: Node, epoch: int, artifacts: Sequence[CompletionArtifact], ids: Sequence[str]
    ) -> list[StoredArtifact]:
        return stored_artifacts(chunk.chunk_id, node, epoch, artifacts, artifact_ids=ids)

    def resolve(
        self, decision: GateDecision, *, choice: str, resolved_by: Actor, note: str | None = None
    ) -> ResolutionResult:
        """Record a choice and the resolver's ``note``, first-write-wins — a losing resolve's note is dropped
        with its choice. Takes the loaded decision (``bzh:domain-takes-objects``), not a bare
        ``decision_id``, and decides from the decision and its chunk's facts re-read under the chunk's
        lock in the unit that writes the resolution (``bzh:write-reestablishes-read``):
        :meth:`GateDecision.require_resolvable` decides the refusals, and a decision already resolved
        loses to that resolution and writes nothing."""
        with self._transactions.begin() as unit:
            locked = unit.lock_chunks([decision.chunk_id])
            current = self._decisions.get_decision(decision.decision_id, transaction=locked) or decision
            facts = ChunkFacts.or_default(self._facts.load_facts(decision.chunk_id, transaction=locked))
            current.require_resolvable(choice=choice, chunk_status=facts.status())
            lost = lost_to(current)
            if lost is not None:
                return lost
            at = self._clock.now()
            person = person_of(resolved_by)
            won = self._decisions.record_decision_resolution(
                decision.decision_id,
                choice=choice,
                resolved_by=person,
                at=at,
                overrode_red_checks=current.overrides_red_checks(choice),
                note=person_note(note),
                transaction=locked,
            )
            if won:
                act = act_by(
                    resolved_by,
                    "decision.resolve",
                    Permission.GATE_RESOLVE,
                    Subject("decision", current.decision_id, current.node_name),
                    project_id=current.project_id,
                    chunk_id=current.chunk_id,
                    at=at,
                )
                self._acts.record(act, transaction=locked)
                return ResolutionResult(resolved=True, choice=choice, resolved_by=person)
            # The resolution row's uniqueness backstop found a winner the re-read did not.
            winner = self._decisions.get_decision(decision.decision_id, transaction=locked)
            lost = lost_to(winner) if winner is not None else None
            assert lost is not None
            return lost


class RequeueService:
    """Close an open escalation by supersession — ``winter hub chunk requeue`` — reopening a human-judged node's
    gate."""

    def __init__(
        self,
        *,
        movement: IWriteChunkMovementRepository,
        route: IWriteChunkRouteRepository,
        facts: IReadChunkFactsRepository,
        decisions: IWriteChunkDecisionsRepository,
        record: IReadChunkRecordRepository,
        graphs: IReadGraphRepository,
        transactions: IHubTransactions,
        clock: IClock,
        closer_available: Callable[[str], bool],
        acts: IWriteActRepository,
        events: EventLogService,
    ) -> None:
        self._movement = movement
        self._route = route
        self._facts = facts
        self._decisions = decisions
        self._record = record
        self._graphs = graphs
        self._transactions = transactions
        self._clock = clock
        self._closer_available = closer_available
        self._events = events
        self._acts = acts

    def requeue(self, chunk: Chunk, *, by: Actor, note: str | None = None) -> int:
        """Supersede the open escalation as ``by`` with ``note``, release the route, and reopen a human-judged node's
        gate (:meth:`ChunkFacts.requeue_reopens_gate`), all in one locked unit. Raises :class:`NotEscalated` unless
        ``needs_human`` under that lock (``bzh:store-exclusive-write``), and :class:`ChunkNotFound` for a chunk gone
        there. Publishes the gate's close-skip events; returns the ``requeues.id``."""
        with self._transactions.begin() as unit:
            transaction = unit.lock_chunks([chunk.chunk_id])
            facts = self._facts.load_facts(chunk.chunk_id, transaction=transaction)
            if facts is None:
                raise ChunkNotFound(chunk.chunk_id)
            if not facts.admits(ChunkVerb.REQUEUE):
                raise NotEscalated(f"chunk {chunk.chunk_id} is not escalated (needs_human)")
            now = self._clock.now()
            requeue_id = self._movement.record_requeue(  # supersedes escalation
                chunk.chunk_id, at=now, by=person_of(by), note=person_note(note), transaction=transaction
            )
            # A detached chunk holds no route: there is nothing to release.
            if self._route.route_of(chunk.chunk_id, transaction=transaction) is not None:
                self._route.record_route_released(
                    chunk.chunk_id, at=now, cause=RouteReleaseCause.REQUEUE, transaction=transaction
                )  # -> ready, re-leasable
            # Re-read under the lock, so a re-pin that landed since the caller's load names the right graph.
            current = self._record.get(chunk.chunk_id, transaction=transaction)
            if current is None:
                raise ChunkNotFound(chunk.chunk_id)
            close_skipped = self._reopen_gate(current, facts, transaction)
            self._acts.record(
                chunk_act(by, "requeue", chunk.chunk_id, current.project_id, at=now), transaction=transaction
            )
        self._events.publish(*close_skipped_events(close_skipped, chunk=current))
        return requeue_id

    def _reopen_gate(self, chunk: Chunk, facts: ChunkFacts, transaction: LockedTransaction) -> tuple[int, ...]:
        """Open the current node's gate at the epoch the chunk stands at, with no claimant. A node the pinned
        graph does not carry opens nothing and refuses nothing."""
        graph = self._graphs.get(chunk.graph_id)
        node = facts.current_node(graph) if graph is not None else None
        if graph is None or node is None or not facts.requeue_reopens_gate(node.node_id):
            return ()
        return open_graph_gate_on_arrival(
            self._decisions,
            self._facts,
            transaction,
            self._clock,
            chunk_id=chunk.chunk_id,
            graph=graph,
            node_id=node.node_id,
            epoch=facts.epoch_floor(),
            close_decision=decide_close_enqueue(chunk.work_refs, self._closer_available),
        )
