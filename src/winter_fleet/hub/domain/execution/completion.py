"""Completion rules — what one node-step's completion does, decided on loaded values.

Every rule here is pure: it takes the chunk, its facts, the graphs, and the submission, and
returns a decision — the plan to record, the landing to migrate onto, the next step to answer
with — or raises a :class:`CompletionRefused` carrying the failure detail."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from winter_fleet.foundation.artifacts import ArtifactKind
from winter_fleet.foundation.check_report import Report
from winter_fleet.foundation.chunk_migration import MigrationMode
from winter_fleet.foundation.completion_gates import ChecksGate
from winter_fleet.foundation.escalation_causes import EscalationCause
from winter_fleet.foundation.migration_source import MigrationSource
from winter_fleet.foundation.node_steps import Executor, JudgedBy
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.artifact.model import StoredArtifact
from winter_fleet.hub.domain.chunk.model import (
    Chunk,
    ChunkFacts,
    DecisionChoice,
    DecisionFact,
    EscalationFact,
    GateDecision,
    MigrationFact,
)
from winter_fleet.hub.domain.execution.auth.produces import Produces
from winter_fleet.hub.domain.execution.eligibility import requires_shell
from winter_fleet.hub.domain.execution.submissions import Completion, CompletionArtifact
from winter_fleet.hub.domain.graph.model import RESERVED_TERMINAL, Edge, FollowLatest, Graph, GraphStanding, Node


class CompletionRefused(Exception):
    """A completion (or gate submission) refused before anything is recorded; ``detail`` is the
    failure the runner is answered with."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class CompletionNotAtCurrentNode(CompletionRefused):
    """The current attempt reported from a node the chunk does not stand at."""


class ChunkEscalated(CompletionRefused):
    """The attempt escalated; nothing it reports moves the chunk until something supersedes it."""


class OpenQuestion(CompletionRefused):
    """The attempt asked a question still unanswered; it moves on once a human answers."""


class HubExecutedNode(CompletionRefused):
    """The node is hub-executed: the hub's own executor authors its transitions."""


class GateDecisionOpen(CompletionRefused):
    """A runner-configured gate decision is open at this node-step; only its resolution moves on."""


class GateResolutionUnapplied(CompletionRefused):
    """A runner-configured gate at this node-step is resolved but no transition has carried it:
    only the resolving transition, naming the decision, moves on — to the resolved choice."""


class AmbiguousGateDecision(CompletionRefused):
    """More than one unclosed decision belongs to the node's current visit — historical duplicate
    gates. Every exit and every fresh gate is refused; no winner is picked."""


def visit_gate(facts: ChunkFacts, node: Node) -> DecisionFact | None:
    """The current visit's unclosed decision at ``node`` (:meth:`ChunkFacts.visit_decisions`), or
    ``None``; more than one is refused (:class:`AmbiguousGateDecision`)."""
    members = facts.visit_decisions(node.node_id)
    if len(members) > 1:
        ids = ", ".join(sorted(d.decision_id for d in members))
        raise AmbiguousGateDecision(
            f"node `{node.name}` holds more than one unconsumed decision in its current visit ({ids})"
        )
    return members[0] if members else None


def refuse_unconsumed_gate(node: Node, gate: GateDecision | None) -> None:
    """Refuse a fresh exit or a fresh gate while ``gate`` — the current visit's unconsumed decision —
    stands: open (:class:`GateDecisionOpen`), or resolved and awaiting its resolving transition
    (:class:`GateResolutionUnapplied`)."""
    if gate is None or gate.transitioned:
        return
    if gate.is_open:
        raise GateDecisionOpen(f"decision {gate.decision_id} is open at node `{node.name}` — resolve it")
    raise GateResolutionUnapplied(
        f"decision {gate.decision_id} at node `{node.name}` is resolved to "
        f"`{gate.resolved_choice}` — submit its resolving transition with decision_id"
    )


def competing_gate(facts: ChunkFacts, node: Node, *, epoch: int) -> DecisionFact | None:
    """The current visit's unconsumed decision a fresh gate at ``epoch`` competes with, or ``None``.
    A decision at this very ``epoch`` is a racing duplicate of the submission, left for the record's own
    replay answer. More than one is refused (:class:`AmbiguousGateDecision`, from :func:`visit_gate`)."""
    visit = visit_gate(facts, node)
    if visit is None or visit.epoch == epoch:
        return None
    return visit


def refuse_unresolving(
    decision: GateDecision | None, submission: Completion, *, chunk: Chunk, node: Node, in_visit: bool
) -> None:
    """:class:`CompletionRefused` unless ``decision`` is this chunk's and ``node``'s, resolved to
    ``submission.choice``; ``in_visit`` says whether it is the node's current-visit decision."""
    detail = (
        f"decision {submission.decision_id} does not match node `{node.name}`"
        if decision is None
        else decision.resolving_refusal(
            chunk_id=chunk.chunk_id,
            node_id=node.node_id,
            node_name=node.name,
            in_visit=in_visit,
            choice=submission.choice,
        )
    )
    if detail is not None:
        raise CompletionRefused(detail)


# The escalations a repeat of the same report is answered over, with no write.
HUB_AUTHORED_ESCALATIONS = (EscalationCause.MIGRATION_TARGET_UNRESOLVABLE, EscalationCause.ESCALATE_CHOICE)


def refuse_incoherent_attempt(
    facts: ChunkFacts, graph: Graph, *, from_node: Node, epoch: int, re_escalating: bool = False
) -> None:
    """Refuse a report the attempt at ``epoch`` cannot make — one epoch is one node-step attempt.
    At the current epoch the report must come from the current node (:class:`CompletionNotAtCurrentNode`);
    an attempt whose own escalation is open (:class:`ChunkEscalated`) or whose own question is unanswered
    (:class:`OpenQuestion`) is parked. The hub's own migration-target or escalate-choice escalation parks only a report
    that would record a write: one that would re-escalate (``re_escalating``, see :func:`re_escalates`)
    passes, to be answered with no write. A report at another epoch is left to the write fence."""
    if epoch == facts.epoch_floor():
        current = facts.current_node(graph)
        if current is not None and current.node_id != from_node.node_id:
            raise CompletionNotAtCurrentNode(
                f"node `{from_node.name}` is not the chunk's current node `{current.name}` at epoch {epoch}"
            )
    escalation = facts.open_escalation_at(epoch)
    if escalation is not None and not (re_escalating and escalation.cause in HUB_AUTHORED_ESCALATIONS):
        raise ChunkEscalated(f"the attempt at epoch {epoch} escalated — requeue the chunk before it moves on")
    asked = facts.open_questions_at(epoch)
    if asked:
        raise OpenQuestion(f"question {asked[0].question_id} is open — answer it before the chunk moves on")


def re_escalates(
    facts: ChunkFacts,
    edge: Edge | None,
    targets: MigrationTargets,
    *,
    epoch: int,
    node: Node,
    choice: str,
) -> bool:
    """Whether taking ``edge`` at ``epoch`` would only re-escalate — answered ``escalated`` with
    nothing written: it crosses graphs to the very target that still names no enabled graph the
    attempt at ``epoch`` already escalated over, or it is the very ``escalate`` choice
    the attempt at ``epoch`` already escalated by. An unresolvable target is the same only when ``node``
    and ``choice`` match too: a different choice to the same graph is a different report."""
    if edge is None:
        return False
    if edge.escalates:
        escalation = facts.open_escalation_at(epoch)
        return (
            escalation is not None
            and escalation.cause == EscalationCause.ESCALATE_CHOICE
            and _same_completion(escalation, node, choice, edge)
        )
    if edge.target_graph is None or targets.cross_graph is not None:
        return False
    escalation = facts.open_escalation_at(epoch)
    return (
        escalation is not None
        and escalation.cause == EscalationCause.MIGRATION_TARGET_UNRESOLVABLE
        and _same_completion(escalation, node, choice, edge)
    )


def refuse_hub_executed(from_node: Node) -> None:
    """Refuse a runner's report out of a hub-executed node (:class:`HubExecutedNode`)."""
    if from_node.executor is Executor.HUB:
        raise HubExecutedNode(f"node `{from_node.name}` is hub-executed — the hub authors its transitions")


def require_shell_evidence(node: Node, submission: Completion) -> None:
    """Only one valid report can authorize a shell choice."""
    if submission.check_results or submission.decision_id is not None:
        raise CompletionRefused("shell completions cannot carry inline checks or a decision")
    if len(submission.artifacts) != 1:
        raise CompletionRefused("shell completion requires exactly one check-report asset")
    artifact = submission.artifacts[0]
    if (
        len(node.produces) != 1
        or node.produces[0].name != "check-report"
        or node.produces[0].kind != ArtifactKind.ASSET
        or artifact.kind != ArtifactKind.ASSET
        or artifact.name != "check-report"
        or artifact.attached
        or artifact.content is None
        or any(v is not None for v in (artifact.repo, artifact.forge, artifact.branch_name, artifact.commit_hash))
    ):
        raise CompletionRefused("invalid check-report asset")
    try:
        report = Report.model_validate_json(artifact.content)
    except ValueError as exc:
        raise CompletionRefused("invalid check-report content") from exc
    if report.outcome != submission.choice:
        raise CompletionRefused("choice does not match report outcome")


def gate_refusal(graph: Graph, from_node_id: str) -> Node:
    """Only a known, non-shell node with choices can accept a runner-config gate."""
    node = graph.node_by_id(from_node_id)
    if node is None:
        raise CompletionRefused(f"no node {from_node_id} in graph {graph.graph_id}")
    if node.mode == "shell":
        raise CompletionRefused(f"shell node `{node.name}` cannot accept a runner-configured gate")
    if not node.choices:
        raise CompletionRefused(f"node {node.name} has no choices to gate")
    return node


def decision_choices(node: Node) -> list[DecisionChoice]:
    """A gate decision's choices — the node's own choice set."""
    return [
        DecisionChoice(name=c.name, description=c.description, requires_checks=c.requires_checks) for c in node.choices
    ]


@domain_model
@dataclass(frozen=True)
class Destination:
    """Where an edge routes inside its own graph: the reserved terminal, a node id, or ``None``
    for a name no node there carries."""

    node_id: str | None

    @classmethod
    def of(cls, graph: Graph, edge: Edge) -> Destination:
        if edge.to_node_name == RESERVED_TERMINAL:
            return cls(RESERVED_TERMINAL)
        node = graph.node_by_name(edge.to_node_name)
        return cls(node.node_id if node is not None else None)


@domain_model
@dataclass(frozen=True)
class CompletionPlan:
    """The edge a completion takes and where it lands in its own graph; ``to_node_id`` is
    ``None`` when the edge crosses graphs, which migrates the chunk instead, or escalates it."""

    edge: Edge
    to_node_id: str | None

    @property
    def escalates(self) -> bool:
        return self.edge.escalates

    @property
    def migrates(self) -> bool:
        return self._crosses_graphs()

    def _crosses_graphs(self) -> bool:
        return self.to_node_id is None and not self.edge.escalates

    @classmethod
    def plain(
        cls,
        graph: Graph,
        from_node: Node,
        submission: Completion,
        *,
        open_gate: GateDecision | None,
        produces_mode: str,
    ) -> CompletionPlan:
        """A completion carrying no decision id. ``open_gate`` is the current visit's unconsumed
        decision (:func:`visit_gate`), whichever claim or lease opened it. Refusals, in order: leaving
        a human-judged node (only its resolving transition may), that decision
        (:func:`refuse_unconsumed_gate`), an
        unknown choice, a red check on a choice that requires green ones — a cross-graph choice
         included — then the ``produces`` backstop, and, for a local edge, its destination."""
        if from_node.judged_by is JudgedBy.HUMAN:
            raise CompletionRefused(f"human signoff required: node `{from_node.name}` is a gate — resolve its decision")
        refuse_unconsumed_gate(from_node, open_gate)
        edge = graph.edge_for_choice(from_node.node_id, submission.choice)
        if edge is None:
            raise CompletionRefused(f"node {from_node.name} has no choice `{submission.choice}`")
        selected = next((c for c in from_node.choices if c.name == submission.choice), None)
        if selected is not None and ChecksGate(selected.requires_checks, submission.check_results).violated:
            raise CompletionRefused(f"choice `{submission.choice}` requires green checks but a check is red")
        if from_node.mode != "shell":
            produces_rejection = Produces(from_node, submission.artifacts).rejection(mode=produces_mode)
            if produces_rejection is not None:
                raise CompletionRefused(produces_rejection)
        if edge.target_graph is not None or edge.escalates:
            return cls(edge, None)
        to_node_id = cls._destination(graph, edge, submission.choice)
        return cls(edge, to_node_id)

    @classmethod
    def resolving(
        cls,
        graph: Graph,
        gate_node: Node,
        submission: Completion,
        decision: GateDecision | None,
        *,
        chunk: Chunk,
        facts: ChunkFacts,
    ) -> CompletionPlan:
        """The resolving transition out of a gate: the named decision must be this gate's, the
        current visit's (:func:`visit_gate`, for a human and a runner node alike), resolved, and to
        this choice; then the edge and destination refusals."""
        visit = visit_gate(facts, gate_node)
        in_visit = visit is not None and decision is not None and visit.decision_id == decision.decision_id
        refuse_unresolving(decision, submission, chunk=chunk, node=gate_node, in_visit=in_visit)
        edge = graph.edge_for_choice(gate_node.node_id, submission.choice)
        if edge is None:
            raise CompletionRefused(f"gate `{gate_node.name}` has no choice `{submission.choice}`")
        if edge.target_graph is not None or edge.escalates:
            return cls(edge, None)
        return cls(edge, cls._destination(graph, edge, submission.choice))

    @staticmethod
    def _destination(graph: Graph, edge: Edge, choice: str) -> str:
        to_node_id = Destination.of(graph, edge).node_id
        if to_node_id is None:
            raise CompletionRefused(f"choice `{choice}` routes to unknown node {edge.to_node_name}")
        return to_node_id


class ReplayedMigration(StrEnum):
    """How a completion whose migration already landed at its (node, epoch) is answered."""

    #: A restart's own re-pin retained the route: the displaced attempt is fenced like any stale one.
    SUPERSEDED_BY_RESTART = "superseded-by-restart"
    #: The migration landed on a hub-executed node and retained the route.
    HUB_NODE_TAKEN = "hub-node-taken"
    #: A runner-landing migration, which released the route.
    MIGRATED = "migrated"


def replayed_migration(facts: ChunkFacts, *, from_node_id: str, epoch: int) -> ReplayedMigration:
    """Classify the migration already recorded at ``(from_node_id, epoch)``."""
    replayed = next((m for m in facts.migrations if m.from_node_id == from_node_id and m.epoch == epoch), None)
    if replayed is not None and replayed.source is MigrationSource.RESTART:
        return ReplayedMigration.SUPERSEDED_BY_RESTART
    if replayed is not None and replayed.landed_node_executor is Executor.HUB:
        return ReplayedMigration.HUB_NODE_TAKEN
    return ReplayedMigration.MIGRATED


@domain_model
@dataclass(frozen=True)
class UnresolvableTarget:
    """The hub's escalation when a cross-graph edge names no enabled graph."""

    takeover_command: str
    detail: str
    cause: EscalationCause = EscalationCause.MIGRATION_TARGET_UNRESOLVABLE

    @classmethod
    def of(cls, node: Node, choice: str, edge: Edge) -> UnresolvableTarget:
        return cls(
            takeover_command=(
                f"cross-graph target `{edge.target_graph}` names no enabled graph — mint a graph "
                f"named `{edge.target_graph}` (or edit the choice), then requeue this chunk"
            ),
            detail=(
                f"node `{node.name}` took choice `{choice}`, whose cross-graph target graph "
                f"`{edge.target_graph}` names no enabled graph"
            ),
        )


@domain_model
@dataclass(frozen=True)
class EscalateChoice:
    """The hub's escalation when a worker or a gate takes a choice whose ``to:`` is the reserved ``escalate``."""

    takeover_command: str
    detail: str
    cause: EscalationCause = EscalationCause.ESCALATE_CHOICE

    @classmethod
    def of(cls, node: Node, choice: str) -> EscalateChoice:
        return cls(
            takeover_command=(
                f"node `{node.name}` escalated through choice `{choice}` — read any assets the node produced, "
                f"then requeue this chunk with a note that settles it"
            ),
            detail=f"node `{node.name}` took choice `{choice}`, which escalates for a human",
        )


@domain_model
@dataclass(frozen=True)
class MigrationTargets:
    """The graphs one completion may move the chunk onto, from what the edge loaded. Each is total:
    an unresolvable or retired target is ``None``. An explicit intent outranks follow-latest."""

    cross_graph: Graph | None
    intended: Graph | None
    follow_latest: Graph | None

    @staticmethod
    def cross_graph_name(graph: Graph, submission: Completion) -> str | None:
        """The graph name the submitted choice's edge crosses into, or ``None`` when it stays."""
        return graph.cross_graph_target_name(submission.from_node_id, submission.choice)

    @classmethod
    def of(
        cls,
        chunk: Chunk,
        graph: Graph,
        *,
        cross_graph: Graph | None,
        intent_graph: Graph | None,
        intent_retired: bool,
        follow_latest: FollowLatest,
        newest_same_name: Graph | None,
    ) -> MigrationTargets:
        """``cross_graph`` is the enabled graph the edge names; ``intent_graph`` the intent's graph
        by id (with ``intent_retired``); ``newest_same_name`` the newest enabled mint of the pinned
        graph's name. A retired or unminted intent target leaves the intent set and moves nothing."""
        intent = chunk.intended_migration
        intended = (
            intent_graph
            if intent is not None
            and intent_graph is not None
            and GraphStanding(intent_graph, retired=intent_retired).targetable()
            else None
        )
        drift = follow_latest.target(graph, newest_same_name) if intent is None else None
        return cls(cross_graph=cross_graph, intended=intended, follow_latest=drift)


@domain_model
@dataclass(frozen=True)
class Landing:
    """Where a migration lands the chunk: the target graph and node, why, whether it clears the
    standing intent, and the model the edge re-pins (``None`` keeps it)."""

    graph: Graph
    node_id: str
    source: MigrationSource
    clear_intent: bool = False
    model: str | None = None

    @property
    def node(self) -> Node | None:
        return self.graph.node_by_id(self.node_id)

    @property
    def releases_route(self) -> bool:
        """A landing on a hub-executed node keeps the route; every other landing gives it back."""
        return self._lands_off_hub()

    def _lands_off_hub(self) -> bool:
        node = self.node
        return node is None or node.executor is not Executor.HUB

    def needs_shell_holder(self) -> bool:
        return not self.releases_route and requires_shell(self.graph)

    def refused_handoff(self, node: Node, choice: str, *, compatible_holder: bool) -> RefusedHandoff | None:
        target = self.node
        if self.releases_route and (node.mode == "shell" or (target is not None and target.mode == "shell")):
            reason = "would release the workspace"
        elif self.needs_shell_holder() and not compatible_holder:
            reason = "would retain a route without shell support"
        else:
            return None
        return RefusedHandoff(
            takeover_command="Preserve the runner workspace and resolve the migration before requeueing.",
            detail=(
                f"{RefusedHandoff.source(node, choice)} to graph `{self.graph.name}` "
                f"node `{target.name if target else self.node_id}` {reason}"
            ),
        )

    @classmethod
    def authored(cls, edge: Edge, target_graph: Graph, from_node: Node) -> Landing:
        """An authored cross-graph edge: the same-named node on the target, else its entry."""
        return cls(
            graph=target_graph,
            node_id=MigrationFact.landing_node(target_graph, from_node.name),
            source=MigrationSource.AUTHORED_EDGE,
            model=edge.model,
        )

    @classmethod
    def consult(cls, chunk: Chunk, edge: Edge, targets: MigrationTargets) -> Landing | None:
        """The transition-time consult, once a plain transition's destination resolved. With an
        intent: none while its target is unresolved; ``forced`` lands on the intent's node; ``auto``
        lands on the destination's same-named node, else none (the intent stays). With no intent,
        follow-latest lands on the same-named node — except a transition into the reserved
        terminal, which would restart the workflow on the target's entry."""
        intent = chunk.intended_migration
        if intent is None:
            if targets.follow_latest is None or edge.to_node_name == RESERVED_TERMINAL:
                return None
            return cls(
                graph=targets.follow_latest,
                node_id=MigrationFact.landing_node(targets.follow_latest, edge.to_node_name),
                source=MigrationSource.FOLLOW_LATEST,
            )
        target = targets.intended
        if target is None:
            return None
        if intent.mode is MigrationMode.FORCED:
            assert intent.node_name is not None  # request-time validation requires this for `forced`
            landed_name = intent.node_name
        elif target.node_by_name(edge.to_node_name) is not None:
            landed_name = edge.to_node_name
        else:
            return None
        landed = target.node_by_name(landed_name)
        assert landed is not None, f"consult resolved landed node `{landed_name}` on graph {target.graph_id}"
        return cls(graph=target, node_id=landed.node_id, source=MigrationSource.INTENT, clear_intent=True)


@domain_model
@dataclass(frozen=True)
class RefusedHandoff:
    """A migration that would lose the workspace at a shell boundary."""

    takeover_command: str
    detail: str
    cause: EscalationCause = EscalationCause.SHELL_HANDOFF_REFUSED

    @staticmethod
    def source(node: Node, choice: str) -> str:
        return f"Refused shell handoff from `{node.name}` ({node.node_id}) choice `{choice}`"


def _same_completion(escalation: EscalationFact, node: Node, choice: str, edge: Edge) -> bool:
    """Only rows predating completion identity need the legacy detail comparison."""
    if escalation.source_node_id is not None or escalation.choice is not None:
        return escalation.source_node_id == node.node_id and escalation.choice == choice
    if escalation.cause == EscalationCause.SHELL_HANDOFF_REFUSED:
        return escalation.detail is not None and escalation.detail.startswith(RefusedHandoff.source(node, choice))
    if escalation.cause == EscalationCause.MIGRATION_TARGET_UNRESOLVABLE:
        return escalation.detail == UnresolvableTarget.of(node, choice, edge).detail
    return (
        escalation.cause == EscalationCause.ESCALATE_CHOICE
        and escalation.detail == EscalateChoice.of(node, choice).detail
    )


def replayed_escalation(facts: ChunkFacts, node: Node, submission: Completion, edge: Edge | None) -> str | None:
    """A recorded shell refusal wins even if the destination now resolves differently."""
    escalation = facts.open_escalation_at(submission.epoch)
    if escalation is None or escalation.detail is None or edge is None:
        return None
    if escalation.cause != EscalationCause.SHELL_HANDOFF_REFUSED and not (
        node.mode == "shell" and escalation.cause == EscalationCause.MIGRATION_TARGET_UNRESOLVABLE
    ):
        return None
    return escalation.detail if _same_completion(escalation, node, submission.choice, edge) else None


class NextStepKind(StrEnum):
    """What a recorded transition hands the runner next."""

    DONE = "done"
    MISSING = "missing"
    HUB_TAKES = "hub-takes"
    GATE = "gate"
    ADVANCE = "advance"


@domain_model
@dataclass(frozen=True)
class NextStep:
    """The step after a transition into ``to_node_id``: the terminal ends the chunk; a
    hub-executed node is taken over by the hub; a human-judged node parks on a gate; any other
    node advances the runner with its envelope."""

    kind: NextStepKind
    node: Node | None = None

    @classmethod
    def of(cls, graph: Graph, to_node_id: str) -> NextStep:
        if to_node_id == RESERVED_TERMINAL:
            return cls(NextStepKind.DONE)
        node = graph.node_by_id(to_node_id)
        if node is None:
            return cls(NextStepKind.MISSING)
        if node.executor is Executor.HUB:
            return cls(NextStepKind.HUB_TAKES, node)
        if node.judged_by is JudgedBy.HUMAN:
            return cls(NextStepKind.GATE, node)
        return cls(NextStepKind.ADVANCE, node)

    @property
    def starts_runner_visit(self) -> bool:
        """Whether entering the node starts a runner's visit — no gate, hub step, or terminal does."""
        return self.kind is NextStepKind.ADVANCE


def stored_artifacts(
    chunk_id: str, node: Node, epoch: int, artifacts: Sequence[CompletionArtifact], *, artifact_ids: Sequence[str]
) -> list[StoredArtifact]:
    """The artifact rows a submission lands, one minted id each."""
    rows: list[StoredArtifact] = []
    for artifact, artifact_id in zip(artifacts, artifact_ids, strict=True):
        is_commit = artifact.kind is ArtifactKind.GIT_COMMIT
        rows.append(
            StoredArtifact(
                kind=artifact.kind,
                name=artifact.name,
                data=f"{artifact.branch_name}:{artifact.commit_hash}" if is_commit else (artifact.content or ""),
                repo=artifact.repo if is_commit else None,
                forge=artifact.forge if is_commit else None,
                artifact_id=artifact_id,
                chunk_id=chunk_id,
                node_id=node.node_id,
                node_name=node.name,
                epoch=epoch,
            )
        )
    return rows
