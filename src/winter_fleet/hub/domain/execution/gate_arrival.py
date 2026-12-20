"""A graph gate opens a decision as a chunk lands on it, and a requeue reopens one at the (chunk, node, epoch) an
escalation closed."""

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.ids import Id, IdPrefix
from winter_fleet.hub.domain.chunk.model import ChunkFacts, CloseEnqueueDecision
from winter_fleet.hub.domain.chunk.ports.decisions import IWriteChunkDecisionsRepository
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.fence import Claimant, EpochAdmission, FenceRefusal
from winter_fleet.hub.domain.execution.completion import NextStep, NextStepKind, decision_choices
from winter_fleet.hub.domain.graph.model import Graph
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction


def open_graph_gate_on_arrival(
    decisions: IWriteChunkDecisionsRepository,
    facts: IReadChunkFactsRepository,
    transaction: LockedTransaction,
    clock: IClock,
    *,
    chunk_id: str,
    graph: Graph,
    node_id: str,
    epoch: int,
    close_decision: CloseEnqueueDecision,
    claimant: Claimant | None = None,
) -> tuple[int, ...]:
    """Join the landing or requeue write's unit, claimant-less for a restart or requeue. Answers the
    ``work-item-close-skipped`` event ids for the unit's owner to publish. The terminal verdict and vacated keys are
    read in ``transaction``, after what the unit already wrote (``bzh:write-reestablishes-read``)."""
    step = NextStep.of(graph, node_id)
    if step.kind is not NextStepKind.GATE or step.node is None:
        return ()
    current = facts.load_facts(chunk_id, transaction=transaction)
    result = decisions.record_decision(
        decision_id=Id.mint(IdPrefix.DECISION, clock).value,
        chunk_id=chunk_id,
        node_id=step.node.node_id,
        node_name=step.node.name,
        epoch=epoch,
        admission=EpochAdmission.CURRENT,
        terminal=ChunkFacts.terminal_verdict(current),
        claimant=claimant,
        choices=decision_choices(step.node),
        at=clock.now(),
        artifacts=[],
        imposed_by_runner_id=None,
        close_decision=close_decision,
        vacated=ChunkFacts.or_default(current).vacated_decision_ids(),
        transaction=transaction,
    )
    if isinstance(result, FenceRefusal):
        raise RuntimeError(f"gate arrival refused after movement: {result.detail}")
    return result.close_skipped
