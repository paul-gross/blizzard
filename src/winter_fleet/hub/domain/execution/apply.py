"""Completion apply — the advancement checkpoint.

One node-step's completion is applied here. The write is **atomic**, **epoch-fenced**,
and **idempotent** — and the idempotency probe runs **before** the terminal check. A
transition **into** a human-judged node opens a decision and parks; leaving one is legal
only as the resolving transition."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.crash import crashpoint
from winter_fleet.foundation.ids import Id, IdPrefix
from winter_fleet.foundation.node_steps import ApplyOutcome
from winter_fleet.foundation.roles import domain_model
from winter_fleet.foundation.transition_reason import normalize_transition_reason
from winter_fleet.hub.domain.artifact.model import StoredArtifact
from winter_fleet.hub.domain.chunk.event_log import EventLogService, close_skipped_events
from winter_fleet.hub.domain.chunk.model import Chunk, ChunkFacts, WorkRefLabel, decide_close_enqueue
from winter_fleet.hub.domain.chunk.ports.artifacts import IReadChunkArtifactsRepository
from winter_fleet.hub.domain.chunk.ports.decisions import IWriteChunkDecisionsRepository
from winter_fleet.hub.domain.chunk.ports.escalations import EscalationWrite, IWriteChunkEscalationsRepository
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.fence import Claimant, EpochAdmission, FenceRefusal
from winter_fleet.hub.domain.chunk.ports.movement import IWriteChunkMovementRepository
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.chunk.ports.route import IReadChunkRouteRepository
from winter_fleet.hub.domain.execution.auth.commit_pointer import CommitPointerPolicy
from winter_fleet.hub.domain.execution.auth.produces import PRODUCES_WARN
from winter_fleet.hub.domain.execution.auth.route import ROUTE_TOKEN_WARN, RouteToken
from winter_fleet.hub.domain.execution.auth.shell import ShellAdmission, ShellAttempt, ShellNotHeld, StaleCheckAttempt
from winter_fleet.hub.domain.execution.completion import (
    CompletionPlan,
    CompletionRefused,
    EscalateChoice,
    Landing,
    MigrationTargets,
    NextStep,
    NextStepKind,
    RefusedHandoff,
    ReplayedMigration,
    UnresolvableTarget,
    re_escalates,
    refuse_hub_executed,
    refuse_incoherent_attempt,
    refuse_unconsumed_gate,
    refuse_unresolving,
    replayed_escalation,
    replayed_migration,
    require_shell_evidence,
    stored_artifacts,
    visit_gate,
)
from winter_fleet.hub.domain.execution.envelope import Arrival, Envelope
from winter_fleet.hub.domain.execution.gate_arrival import open_graph_gate_on_arrival
from winter_fleet.hub.domain.execution.submissions import Completion, CompletionArtifact
from winter_fleet.hub.domain.graph.model import Edge, Graph, Node
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions, LockedTransaction, Transaction
from winter_fleet.hub.domain.runners.registration import RetiredRunnerGuard

# The cross-graph migration crash window (``bzh:crash-point-registry``): the whole
# migration is committed but its response is not; the replayed completion re-derives it.
_CP_MIGRATE_AFTER_RECORD = crashpoint(
    "migrate.after-record.before-response",
    "migration recorded (graph/model re-pinned, route released unless hub-landing, artifacts committed);"
    " response not yet returned",
)


@domain_model
@dataclass(frozen=True)
class ApplyResult:
    """:meth:`ApplyService.apply`'s own return — what the apply produced, the envelope the runner
    continues with on ``NEXT`` or the detail of any other outcome, and the identity of the durable
    fact this call itself just wrote. At most one of the two ids is ever set, and only on a
    genuinely fresh write."""

    outcome: ApplyOutcome
    detail: str | None = None
    envelope: Envelope | None = None
    transition_id: str | None = None
    migration_id: str | None = None

    @property
    def fresh_migration(self) -> bool:
        """Whether this call itself migrated the chunk — a replay carries no ``migration_id``."""
        return self._migrated_freshly()

    def _migrated_freshly(self) -> bool:
        return self.outcome is ApplyOutcome.MIGRATED and self.migration_id is not None

    @classmethod
    def failure(cls, detail: str) -> ApplyResult:
        return cls(outcome=ApplyOutcome.FAILURE, detail=detail)

    @classmethod
    def replayed(cls, replay: ReplayedMigration, *, epoch: int) -> ApplyResult:
        """The answer to a completion whose migration already landed at its (node, epoch)."""
        if replay is ReplayedMigration.SUPERSEDED_BY_RESTART:
            return cls.failure(f"superseded by a restart at epoch {epoch}")
        if replay is ReplayedMigration.HUB_NODE_TAKEN:
            return cls.hub_node_taken_replay()
        return cls.migrated_replay()

    @classmethod
    def done(cls, transition_id: str | None) -> ApplyResult:
        return cls(outcome=ApplyOutcome.DONE, detail="chunk reached the terminal", transition_id=transition_id)

    @classmethod
    def advance(cls, envelope: Envelope, transition_id: str | None) -> ApplyResult:
        return cls(outcome=ApplyOutcome.NEXT, envelope=envelope, transition_id=transition_id)

    @classmethod
    def parked(cls, gate_node: Node, transition_id: str | None) -> ApplyResult:
        return cls(
            outcome=ApplyOutcome.PARKED_AT_GATE,
            detail=f"parked at gate `{gate_node.name}`",
            transition_id=transition_id,
        )

    @classmethod
    def escalated(cls, detail: str) -> ApplyResult:
        """The park an escalation the hub itself wrote answers with — ``FAILURE`` would requeue and
        supersede it."""
        return cls(outcome=ApplyOutcome.PARKED_AT_GATE, detail=detail)

    @classmethod
    def unresolved_target(cls, target_graph_name: str | None) -> ApplyResult:
        return cls.escalated(f"cross-graph target `{target_graph_name}` did not resolve; chunk escalated for a human")

    @classmethod
    def escalate_choice(cls, node: Node, choice: str) -> ApplyResult:
        return cls.escalated(f"node `{node.name}` choice `{choice}` escalated the chunk for a human")

    @classmethod
    def taken_over(cls, to_node: Node, transition_id: str | None) -> ApplyResult:
        return cls(
            outcome=ApplyOutcome.HUB_NODE_TAKEN,
            detail=f"hub node `{to_node.name}` took over; poll the chunk for the outcome",
            transition_id=transition_id,
        )

    @classmethod
    def landed_on_hub(cls, landed_node: Node, migration_id: str | None) -> ApplyResult:
        return cls(
            outcome=ApplyOutcome.HUB_NODE_TAKEN,
            detail=f"migration landed on hub node `{landed_node.name}`; poll the chunk for the outcome",
            migration_id=migration_id,
        )

    @classmethod
    def migrated(cls, from_node: Node, target_graph: Graph, migration_id: str | None) -> ApplyResult:
        return cls(
            outcome=ApplyOutcome.MIGRATED,
            detail=f"node `{from_node.name}` migrated the chunk to graph `{target_graph.name}`; re-queued",
            migration_id=migration_id,
        )

    @classmethod
    def migrated_replay(cls) -> ApplyResult:
        """A lost-ack re-flush of a **runner-landing** migration that already landed.
        Carries no node/graph detail: the migration re-pinned the graph, so the natural-key probe
        alone (not a graph lookup) resolves the replay. No fresh fact, so no ``migration_id``."""
        return cls(outcome=ApplyOutcome.MIGRATED, detail="chunk already migrated (replay)")

    @classmethod
    def hub_node_taken_replay(cls) -> ApplyResult:
        """A lost-ack re-flush of a completion whose migration landed on a **hub-executed** node
        (``tests/component/hub/api/test_fleet_migration_apply.py::test_a_replayed_hub_landing_migration_completion_returns_hub_node_taken``)."""
        return cls(outcome=ApplyOutcome.HUB_NODE_TAKEN, detail="chunk migrated onto a hub node (replay)")


@domain_model
@dataclass(frozen=True)
class _Raced:
    """A movement a concurrent submission already recorded at this submission's ``(node, epoch)``:
    the transition's target, or the migration's replay class."""

    transition_to: str | None = None
    migration: ReplayedMigration | None = None


class IHubStepWake(Protocol):
    """Wakes whatever takes hub steps, so a chunk just moved onto a hub node is submitted at once — callable from
    any thread, and a no-op where nothing takes them."""

    def wake(self) -> None: ...


class ApplyService:
    """Apply a node-step completion to a chunk, fenced and idempotent. Orchestration only: it
    reads, probes for replays, asks the completion rules what to do, and records it."""

    def __init__(
        self,
        *,
        facts: IReadChunkFactsRepository,
        records: IReadChunkRecordRepository,
        shell: ShellAdmission,
        movement: IWriteChunkMovementRepository,
        decisions: IWriteChunkDecisionsRepository,
        escalations: IWriteChunkEscalationsRepository,
        transactions: IHubTransactions,
        route: IReadChunkRouteRepository,
        artifacts: IReadChunkArtifactsRepository,
        retired: RetiredRunnerGuard,
        clock: IClock,
        hub_step_wake: IHubStepWake,
        label: WorkRefLabel,
        closer_available: Callable[[str], bool],
        events: EventLogService,
    ) -> None:
        self._facts = facts
        self._records = records
        self._shell = shell
        self._events = events
        self._movement = movement
        self._decisions = decisions
        self._escalations = escalations
        self._transactions = transactions
        self._route = route
        self._artifacts = artifacts
        self._retired = retired
        self._clock = clock
        self._hub_step_wake = hub_step_wake
        self._label = label
        self._closer_available = closer_available

    def apply(
        self,
        chunk: Chunk,
        graph: Graph,
        facts: ChunkFacts | None,
        submission: Completion,
        *,
        route_token_mode: str = ROUTE_TOKEN_WARN,
        produces_mode: str = PRODUCES_WARN,
        targets: MigrationTargets | None = None,
    ) -> ApplyResult:
        """Apply a completion. ``targets`` arrive pre-resolved, each ``None`` naming no enabled graph
        (``bzh:domain-takes-objects``). ``facts`` are the caller's pre-write read: every write decides
        on its own re-read under the chunk's lock (``bzh:write-reestablishes-read``).

        Order is behavior."""
        targets = targets or MigrationTargets(cross_graph=None, intended=None, follow_latest=None)
        self._retired.refuse_if_retired(submission.runner_id, action="completion")
        if facts is None:
            return ApplyResult.failure(f"unknown chunk {chunk.chunk_id}")

        # Probed by natural key ahead of the graph lookup and the route-token check:
        # a migration re-pins the graph and releases the route a replay presents.
        if self._movement.accepted_migration(
            chunk.chunk_id, from_node_id=submission.from_node_id, epoch=submission.epoch
        ):
            replay = replayed_migration(facts, from_node_id=submission.from_node_id, epoch=submission.epoch)
            return ApplyResult.replayed(replay, epoch=submission.epoch)

        # Route-token authorization — ordered ahead of the replay probe and the
        # epoch fence, so a post-release zombie's replay is rejected as a fresh one is.
        rejection = self._check_route_token(chunk, facts, submission, route_token_mode=route_token_mode)
        if rejection is not None:
            return rejection

        from_node = graph.node_by_id(submission.from_node_id)
        if from_node is None:
            return ApplyResult.failure(f"no node {submission.from_node_id} in graph {graph.graph_id}")

        # Idempotent replay first: a completion already applied at this (node, epoch)
        # returns its original outcome — even once the chunk is terminal.
        replayed = self._movement.accepted_transition_target(
            chunk.chunk_id, from_node_id=submission.from_node_id, epoch=submission.epoch
        )
        if replayed is not None:
            return self._respond(chunk, graph, from_node, submission, to_node_id=replayed, is_fresh_apply=False)

        edge = graph.edge_for_choice(from_node.node_id, submission.choice)
        recorded = replayed_escalation(facts, from_node, submission, edge)
        if recorded is not None:
            return ApplyResult.escalated(recorded)
        re_escalating = re_escalates(
            facts,
            edge,
            targets,
            epoch=submission.epoch,
            node=from_node,
            choice=submission.choice,
        )
        try:
            refuse_hub_executed(from_node)
            if from_node.mode == "shell":
                require_shell_evidence(from_node, submission)
            refuse_incoherent_attempt(
                facts, graph, from_node=from_node, epoch=submission.epoch, re_escalating=re_escalating
            )
            # Unconditional and ahead of every dispatch fork, so none carries a `git_commit`
            # missing a repo, branch, or hash.
            policy_rejection = CommitPointerPolicy(submission.artifacts).rejection()
            if policy_rejection is not None:
                raise CompletionRefused(policy_rejection)
            if re_escalating and submission.decision_id is not None:
                # A resolving re-escalation writes nothing: its escalation already closed the decision.
                assert edge is not None
                self._refuse_foreign_decision(chunk, from_node, submission)
                plan = CompletionPlan(edge, None)
            else:
                plan = self._gate_plan(chunk, graph, from_node, submission, facts, produces_mode=produces_mode)
        except CompletionRefused as refused:
            return ApplyResult.failure(refused.detail)

        # A gate's resolving transition carries no artifacts: they landed with
        # the decision, and threading `decision_id` through keeps the gate from staying live.
        resolving = submission.decision_id is not None
        artifacts = () if resolving else submission.artifacts
        if plan.escalates:
            return self._escalate_choice(chunk, graph, from_node, submission, plan.edge, targets, artifacts)
        if plan.migrates:
            return self._migrate_across(chunk, graph, from_node, submission, plan.edge, targets, artifacts)
        assert plan.to_node_id is not None
        # The transition-time consult — after every rejection and before `record_transition`,
        # so a firing intent or follow-latest drift writes no transition row of its own.
        landing = Landing.consult(chunk, plan.edge, targets)
        if landing is not None:
            return self._land_migration(chunk, graph, from_node, submission, landing, artifacts)
        return self._transition(chunk, graph, from_node, submission, plan, artifacts)

    def _refuse_foreign_decision(self, chunk: Chunk, from_node: Node, submission: Completion) -> None:
        """A resolving re-escalation's decision is already closed by its own escalation, so the visit
        membership no longer applies; it must still be this chunk's and node's, resolved to this choice."""
        assert submission.decision_id is not None
        decision = self._decisions.get_decision(submission.decision_id)
        refuse_unresolving(decision, submission, chunk=chunk, node=from_node, in_visit=True)

    def _gate_plan(
        self,
        chunk: Chunk,
        graph: Graph,
        from_node: Node,
        submission: Completion,
        facts: ChunkFacts,
        *,
        produces_mode: str,
    ) -> CompletionPlan:
        """The plan the current visit's gate decision admits — the pre-lock fast path, re-established
        under the chunk's lock by :meth:`_refuse_under_lock`. A resolving transition names its
        decision; a plain one is refused while the visit holds an unconsumed one (:func:`visit_gate`)."""
        if submission.decision_id is not None:
            decision = self._decisions.get_decision(submission.decision_id)
            return CompletionPlan.resolving(graph, from_node, submission, decision, chunk=chunk, facts=facts)
        visit = visit_gate(facts, from_node)
        open_gate = self._decisions.get_decision(visit.decision_id) if visit is not None else None
        return CompletionPlan.plain(graph, from_node, submission, open_gate=open_gate, produces_mode=produces_mode)

    def _refuse_under_lock(
        self,
        chunk: Chunk,
        graph: Graph,
        from_node: Node,
        submission: Completion,
        locked: ChunkFacts,
        *,
        transaction: LockedTransaction,
        re_escalating: bool = False,
    ) -> ApplyResult | None:
        """The failure the facts re-read under the chunk's lock answer this exit with, or ``None`` to
        write it (``bzh:write-reestablishes-read``): an incoherent attempt, then gate legality —
        visit membership, closure, resolution and the chosen choice — re-derived from those facts and
        the decision read in the same unit, never from the pre-lock plan."""
        edge = graph.edge_for_choice(from_node.node_id, submission.choice)
        recorded = replayed_escalation(locked, from_node, submission, edge)
        if recorded is not None:
            return ApplyResult.escalated(recorded)
        if from_node.mode == "shell" and not re_escalating:
            current = self._records.get(chunk.chunk_id, transaction=transaction)
            attempt = ShellAttempt(
                submission.runner_id, submission.route_token, submission.lease_id, submission.epoch, from_node.node_id
            )
            pinned = graph if current is not None and current.graph_id == graph.graph_id else None
            try:
                self._shell.admit(chunk.chunk_id, attempt, locked, pinned, transaction)
            except ShellNotHeld as refusal:
                return ApplyResult.failure(str(refusal))
            except StaleCheckAttempt:
                return ApplyResult.failure("stale shell attempt or missing credentials")
        try:
            refuse_incoherent_attempt(
                locked, graph, from_node=from_node, epoch=submission.epoch, re_escalating=re_escalating
            )
            if re_escalating:
                return None  # nothing is written: the escalation already recorded is the answer
            if submission.decision_id is not None:
                decision = self._decisions.get_decision(submission.decision_id, transaction=transaction)
                CompletionPlan.resolving(graph, from_node, submission, decision, chunk=chunk, facts=locked)
            else:
                visit = visit_gate(locked, from_node)
                refuse_unconsumed_gate(
                    from_node,
                    self._decisions.get_decision(visit.decision_id, transaction=transaction)
                    if visit is not None
                    else None,
                )
        except CompletionRefused as refused:
            return ApplyResult.failure(refused.detail)
        return None

    def _transition(
        self,
        chunk: Chunk,
        graph: Graph,
        from_node: Node,
        submission: Completion,
        plan: CompletionPlan,
        artifacts: Sequence[CompletionArtifact],
    ) -> ApplyResult:
        assert plan.to_node_id is not None
        fresh_transition_id = Id.mint(IdPrefix.TRANSITION, self._clock).value
        artifact_rows = self._artifact_rows(chunk, from_node, submission.epoch, artifacts)
        close_skipped: tuple[int, ...] = ()
        with self._transactions.begin() as unit:
            transaction = unit.lock_chunks([chunk.chunk_id])
            locked = self._facts.load_facts(chunk.chunk_id, transaction=transaction)
            if locked is None:
                return ApplyResult.failure(f"unknown chunk {chunk.chunk_id}")
            # A racing duplicate at this (node, epoch) answers as the replay it is, never as a
            # refusal for no longer standing at `from_node`.
            raced = self._landed_under_lock(locked, submission)
            if raced is None:
                refused = self._refuse_under_lock(chunk, graph, from_node, submission, locked, transaction=transaction)
                if refused is not None:
                    return refused
                transitioned = self._movement.record_transition(
                    transition_id=fresh_transition_id,
                    chunk_id=chunk.chunk_id,
                    from_node_id=from_node.node_id,
                    to_node_id=plan.to_node_id,
                    choice_name=submission.choice,
                    epoch=submission.epoch,
                    admission=EpochAdmission.CURRENT,
                    terminal=ChunkFacts.terminal_verdict(locked),
                    claimant=self._exit_claimant(locked, chunk.chunk_id, submission, transaction=transaction),
                    runner_id=submission.runner_id,
                    at=self._clock.now(),
                    artifacts=artifact_rows,
                    close_decision=decide_close_enqueue(chunk.work_refs, self._closer_available),
                    decision_id=submission.decision_id,
                    reason=normalize_transition_reason(submission.reason, truncated=submission.reason_truncated),
                    starts_next=NextStep.of(graph, plan.to_node_id).kind is NextStepKind.ADVANCE,
                    transaction=transaction,
                )
                if isinstance(transitioned, FenceRefusal):
                    return ApplyResult.failure(transitioned.detail)
                close_skipped = transitioned.close_skipped + open_graph_gate_on_arrival(
                    self._decisions,
                    self._facts,
                    transaction,
                    self._clock,
                    chunk_id=chunk.chunk_id,
                    graph=graph,
                    node_id=plan.to_node_id,
                    epoch=submission.epoch,
                    claimant=self._exit_claimant(locked, chunk.chunk_id, submission, transaction=transaction),
                    close_decision=decide_close_enqueue(chunk.work_refs, self._closer_available),
                )
        self._events.publish(*close_skipped_events(close_skipped, chunk=chunk))
        if raced is not None:
            return self._answer_raced(chunk, graph, from_node, submission, raced)
        return self._respond(
            chunk,
            graph,
            from_node,
            submission,
            to_node_id=plan.to_node_id,
            is_fresh_apply=True,
            edge=plan.edge,
            transition_id=fresh_transition_id,
        )

    def _migrate_across(
        self,
        chunk: Chunk,
        graph: Graph,
        from_node: Node,
        submission: Completion,
        edge: Edge,
        targets: MigrationTargets,
        artifacts: Sequence[CompletionArtifact],
    ) -> ApplyResult:
        """Take a cross-graph edge — land on its resolved target, or escalate once per epoch
        (:meth:`ApplyResult.escalated`)."""
        if targets.cross_graph is not None:
            landing = Landing.authored(edge, targets.cross_graph, from_node)
            return self._land_migration(chunk, graph, from_node, submission, landing, artifacts)
        draft = UnresolvableTarget.of(from_node, submission.choice, edge)
        shell = from_node.mode == "shell"
        return self._escalate(
            chunk,
            graph,
            from_node,
            submission,
            edge,
            targets,
            draft,
            answer=ApplyResult.escalated(draft.detail) if shell else ApplyResult.unresolved_target(edge.target_graph),
            artifact_rows=self._artifact_rows(chunk, from_node, submission.epoch, artifacts) if shell else (),
        )

    def _escalate_choice(
        self,
        chunk: Chunk,
        graph: Graph,
        from_node: Node,
        submission: Completion,
        edge: Edge,
        targets: MigrationTargets,
        artifacts: Sequence[CompletionArtifact],
    ) -> ApplyResult:
        """Take the ``escalate`` choice — write an escalation instead of a transition, once per
        epoch. The worker's reasoning stays in the artifacts it produced, written with the escalation."""
        return self._escalate(
            chunk,
            graph,
            from_node,
            submission,
            edge,
            targets,
            EscalateChoice.of(from_node, submission.choice),
            answer=ApplyResult.escalate_choice(from_node, submission.choice),
            artifact_rows=self._artifact_rows(chunk, from_node, submission.epoch, artifacts),
        )

    def _escalate(
        self,
        chunk: Chunk,
        graph: Graph,
        from_node: Node,
        submission: Completion,
        edge: Edge,
        targets: MigrationTargets,
        draft: EscalateChoice | UnresolvableTarget | RefusedHandoff,
        *,
        answer: ApplyResult,
        artifact_rows: Sequence[StoredArtifact] = (),
    ) -> ApplyResult:
        """Write the hub's own escalation ``draft`` for this completion, deciding from facts re-read
        under the chunk's lock in the unit that writes it (``bzh:write-reestablishes-read``): a
        movement a racing submission recorded at this ``(node, epoch)`` answers as its replay, the
        escalation already written answers ``answer`` and writes nothing, and any other refusal
        :func:`refuse_incoherent_attempt` raises is answered as a failure."""
        close_skipped: tuple[int, ...] = ()
        with self._transactions.begin() as unit:
            locked = unit.lock_chunks([chunk.chunk_id])
            facts = self._facts.load_facts(chunk.chunk_id, transaction=locked)
            if facts is None:
                return ApplyResult.failure(f"unknown chunk {chunk.chunk_id}")
            raced = self._landed_under_lock(facts, submission)
            if raced is None:
                re_escalating = re_escalates(
                    facts,
                    edge,
                    targets,
                    epoch=submission.epoch,
                    node=from_node,
                    choice=submission.choice,
                )
                refused = self._refuse_under_lock(
                    chunk, graph, from_node, submission, facts, transaction=locked, re_escalating=re_escalating
                )
                if refused is not None:
                    return refused
                if not re_escalating:
                    escalated = self._record_escalation(
                        chunk, from_node, submission, facts, draft, artifact_rows, locked
                    )
                    if isinstance(escalated, FenceRefusal):
                        return ApplyResult.failure(escalated.detail)
                    close_skipped = escalated.close_skipped
        self._events.publish(*close_skipped_events(close_skipped, chunk=chunk))
        if raced is not None:
            return self._answer_raced(chunk, graph, from_node, submission, raced)
        return answer

    def _record_escalation(
        self,
        chunk: Chunk,
        from_node: Node,
        submission: Completion,
        facts: ChunkFacts,
        draft: EscalateChoice | UnresolvableTarget | RefusedHandoff,
        artifact_rows: Sequence[StoredArtifact],
        transaction: LockedTransaction,
    ) -> EscalationWrite | FenceRefusal:
        return self._escalations.record_escalation(
            chunk.chunk_id,
            epoch=submission.epoch,
            admission=EpochAdmission.CURRENT,
            terminal=ChunkFacts.terminal_verdict(facts),
            claimant=self._exit_claimant(facts, chunk.chunk_id, submission, transaction=transaction),
            takeover_command=draft.takeover_command,
            at=self._clock.now(),
            decision_id=submission.decision_id,
            cause=draft.cause,
            detail=draft.detail,
            source_node_id=from_node.node_id,
            choice=submission.choice,
            artifacts=artifact_rows,
            close_decision=decide_close_enqueue(chunk.work_refs, self._closer_available),
            transaction=transaction,
        )

    def _land_migration(
        self,
        chunk: Chunk,
        graph: Graph,
        from_node: Node,
        submission: Completion,
        landing: Landing,
        artifacts: Sequence[CompletionArtifact],
    ) -> ApplyResult:
        """Record the migration atomically (fact + re-pin + artifacts + route
        release/retain + intent clear), then govern by the landed node's executor."""
        artifact_rows = self._artifact_rows(chunk, from_node, submission.epoch, artifacts)
        refusal: RefusedHandoff | None = None
        migration_id = Id.mint(IdPrefix.MIGRATION, self._clock).value
        close_skipped: tuple[int, ...] = ()
        with self._transactions.begin() as unit:
            transaction = unit.lock_chunks([chunk.chunk_id])
            locked = self._facts.load_facts(chunk.chunk_id, transaction=transaction)
            if locked is None:
                return ApplyResult.failure(f"unknown chunk {chunk.chunk_id}")
            landed = self._landed_under_lock(locked, submission)
            if landed is None:
                refused = self._refuse_under_lock(chunk, graph, from_node, submission, locked, transaction=transaction)
                if refused is not None:
                    return refused
                refusal = self._shell.handoff_refusal(
                    chunk.chunk_id, landing, from_node, submission.choice, transaction
                )
                if refusal is not None:
                    escalated = self._record_escalation(
                        chunk, from_node, submission, locked, refusal, artifact_rows, transaction
                    )
                    if isinstance(escalated, FenceRefusal):
                        return ApplyResult.failure(escalated.detail)
                    close_skipped = escalated.close_skipped
            if landed is None and refusal is None:
                outcome = self._movement.record_migration(
                    chunk.chunk_id,
                    from_node_id=from_node.node_id,
                    from_graph_id=from_node.graph_id,
                    to_graph_id=landing.graph.graph_id,
                    landed_node_id=landing.node_id,
                    choice_name=submission.choice,
                    decision_id=submission.decision_id,
                    model=landing.model,
                    source=landing.source,
                    epoch=submission.epoch,
                    admission=EpochAdmission.CURRENT,
                    terminal=ChunkFacts.terminal_verdict(locked),
                    claimant=self._exit_claimant(locked, chunk.chunk_id, submission, transaction=transaction),
                    at=self._clock.now(),
                    artifacts=artifact_rows,
                    close_decision=decide_close_enqueue(chunk.work_refs, self._closer_available),
                    release_route=landing.releases_route,
                    clear_intent=landing.clear_intent,
                    migration_id=migration_id,
                    transaction=transaction,
                )
                if isinstance(outcome, FenceRefusal):
                    return ApplyResult.failure(outcome.detail)
                landed = outcome.migration_id if outcome is not None else None
                close_skipped = (outcome.close_skipped if outcome is not None else ()) + open_graph_gate_on_arrival(
                    self._decisions,
                    self._facts,
                    transaction,
                    self._clock,
                    chunk_id=chunk.chunk_id,
                    graph=landing.graph,
                    node_id=landing.node_id,
                    epoch=submission.epoch,
                    close_decision=decide_close_enqueue(chunk.work_refs, self._closer_available),
                )
        self._events.publish(*close_skipped_events(close_skipped, chunk=chunk))
        if isinstance(landed, _Raced):
            return self._answer_raced(chunk, graph, from_node, submission, landed)
        if refusal is not None:
            return ApplyResult.escalated(refusal.detail)
        _CP_MIGRATE_AFTER_RECORD.reached()
        landed_node = landing.node
        if not landing.releases_route:
            assert landed_node is not None
            self._hub_step_wake.wake()
            return ApplyResult.landed_on_hub(landed_node, landed)
        return ApplyResult.migrated(from_node, landing.graph, landed)

    @staticmethod
    def _landed_under_lock(locked: ChunkFacts, submission: Completion) -> _Raced | None:
        """The movement a concurrent submission already recorded at this submission's
        ``(node, epoch)``, read from the facts loaded under the row lock."""
        target = locked.accepted_transition_target(from_node_id=submission.from_node_id, epoch=submission.epoch)
        if target is not None:
            return _Raced(transition_to=target)
        if any(m.from_node_id == submission.from_node_id and m.epoch == submission.epoch for m in locked.migrations):
            return _Raced(
                migration=replayed_migration(locked, from_node_id=submission.from_node_id, epoch=submission.epoch)
            )
        return None

    def _exit_claimant(
        self, facts: ChunkFacts, chunk_id: str, submission: Completion, *, transaction: Transaction | None = None
    ) -> Claimant | None:
        """A restart's gate resolution is carried at its hub-owned epoch, without a new lease.

        The holding route's runner may carry only that visit's resolved decision. Ordinary
        completions still owe a runner-owned epoch and lease; a later restart fences this out.
        The route is read in ``transaction`` when given, beside the facts read there.
        """
        if submission.decision_id is not None and any(
            r.epoch == submission.epoch and r.to_node_id == submission.from_node_id for r in facts.restarts
        ):
            route = self._route.route_of(chunk_id, transaction=transaction)
            if route is not None and route.runner_id == submission.runner_id:
                return None
        return Claimant(submission.runner_id, submission.lease_id)

    def _answer_raced(
        self, chunk: Chunk, graph: Graph, from_node: Node, submission: Completion, raced: _Raced
    ) -> ApplyResult:
        if raced.migration is not None:
            return ApplyResult.replayed(raced.migration, epoch=submission.epoch)
        assert raced.transition_to is not None
        return self._respond(chunk, graph, from_node, submission, to_node_id=raced.transition_to, is_fresh_apply=False)

    def _respond(
        self,
        chunk: Chunk,
        graph: Graph,
        from_node: Node,
        submission: Completion,
        *,
        to_node_id: str,
        is_fresh_apply: bool,
        edge: Edge | None = None,
        transition_id: str | None = None,
    ) -> ApplyResult:
        """Perform the next step's side effects. ``transition_id`` is the fresh row on a fresh
        apply, ``None`` on a replay; every branch carries it through."""
        step = NextStep.of(graph, to_node_id)
        if step.kind is NextStepKind.DONE:
            return ApplyResult.done(transition_id)
        if step.node is None:
            return ApplyResult.failure(f"transition target {to_node_id} is not a node")
        if step.kind is NextStepKind.HUB_TAKES:
            # On BOTH the fresh apply and the replay: the driver's next reconcile submits the visit.
            self._hub_step_wake.wake()
            return ApplyResult.taken_over(step.node, transition_id)
        if step.kind is NextStepKind.GATE:
            return ApplyResult.parked(step.node, transition_id)
        arrival = Arrival(edge) if edge is not None else Arrival.of_choice(graph, from_node, submission.choice)
        envelope = Envelope(
            chunk=chunk,
            graph=graph,
            node=step.node,
            # Resolve latest-per-name as of this visit, even if a later visit has already published.
            artifacts=self._artifacts.load_latest_artifacts(chunk.chunk_id, through_epoch=submission.epoch),
            epoch=submission.epoch,
            arrival_addendum=Arrival(arrival.edge, submission.epoch).instructions(graph),
            label=self._label,
        )
        return ApplyResult.advance(envelope, transition_id)

    def _check_route_token(
        self,
        chunk: Chunk,
        facts: ChunkFacts,
        submission: Completion,
        *,
        route_token_mode: str,
    ) -> ApplyResult | None:
        route = self._route.route_of(chunk.chunk_id)
        detail = RouteToken(
            facts=facts,
            presented=submission.route_token,
            submission_runner_id=submission.runner_id,
            route_runner_id=route.runner_id if route is not None else None,
        ).rejection(mode=route_token_mode)
        return ApplyResult.failure(detail) if detail is not None else None

    def _artifact_rows(
        self, chunk: Chunk, node: Node, epoch: int, artifacts: Sequence[CompletionArtifact]
    ) -> list[StoredArtifact]:
        ids = [Id.mint(IdPrefix.ARTIFACT, self._clock).value for _ in artifacts]
        return stored_artifacts(chunk.chunk_id, node, epoch, artifacts, artifact_ids=ids)
