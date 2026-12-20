"""The reconcile — a tenant's flow lines converged on where its chunks stand, never on an event a caller sends.

Its first pass submits every chunk ``delivering`` at a hub node naming an action with no open submission for that
visit, oldest entry first, refusing a visit that cannot name its resources and escalating a node naming no action; its
second closes every open submission whose chunk has left its visit, as ``withdrawal_for`` answers. Admission then takes
a turn for every visit next on each flow it holds."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.event_log import EventLogKind
from winter_fleet.foundation.hub_event_types import FlowChangeKind
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.actions.visit import VisitRefusal, resolve_visit
from winter_fleet.hub.domain.artifact.model import StoredArtifact
from winter_fleet.hub.domain.chunk.flow_writes import FlowFactWritten
from winter_fleet.hub.domain.chunk.model import Chunk, ChunkFacts
from winter_fleet.hub.domain.chunk.no_code import finished_repos
from winter_fleet.hub.domain.chunk.ports.artifacts import IReadChunkArtifactsRepository
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.config.forges import IReadForgeRepository
from winter_fleet.hub.domain.config.repositories import (
    ConfiguredRepository,
    IReadRepositoryRecordRepository,
    RepositoryId,
)
from winter_fleet.hub.domain.delivery.flows import (
    TURN_INTERRUPTED,
    TURN_SUPERSEDED,
    AdmittedTurn,
    LandingTerms,
    QueueStanding,
    Submission,
    Turn,
    TurnEvent,
    Withdrawal,
    flow_lock,
    held_resources,
    withdrawal_for,
    written_on,
)
from winter_fleet.hub.domain.delivery.landing_projects import read_landing_project, read_landing_projects
from winter_fleet.hub.domain.delivery.lines import FlowLineFactory
from winter_fleet.hub.domain.delivery.ports.flows import IHubStepRefusals, IWriteFlows
from winter_fleet.hub.domain.graph.actions import HubActionCatalogue
from winter_fleet.hub.domain.graph.model import Graph, IReadManyGraphs, Node
from winter_fleet.hub.domain.kernel.locks import LockKey
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions, LockedTransaction, Transaction
from winter_fleet.hub.domain.projects.links import IReadProjectLinks
from winter_fleet.hub.domain.projects.model import IReadProjectRepository
from winter_fleet.hub.domain.projects.targets import (
    BranchTarget,
    ChunkTargetCapture,
    ChunkTargets,
    TargetChunk,
    branches,
)
from winter_fleet.hub.tenancy import TenantClosed

_EVENT_TURN_INTERRUPTED: EventLogKind = "turn-interrupted"

_log = get_logger("winter_fleet.hub.flow_reconcile")


@domain_model
@dataclass(frozen=True)
class LineReconciliation:
    """What one full reconcile of a tenant did: how many visits it submitted and submissions it closed, and the
    arrival floor its next one reads from — the lowest arrival still open, every open submission sitting at or above
    it."""

    submitted: int
    closed: int
    floor: int
    #: Every flow fact the reconcile wrote, in write order, each in its own committed transaction.
    written: tuple[FlowFactWritten, ...] = ()


@domain_model
@dataclass(frozen=True)
class InterruptedTurns:
    """What ending unanswered turns did: how many it ended, and every flow fact those ends wrote, in write order."""

    ended: int = 0
    written: tuple[FlowFactWritten, ...] = ()


@domain_model
@dataclass(frozen=True)
class _Standing:
    """A chunk standing at a hub node that names an action, at the visit's epoch, since ``entered_at``."""

    chunk: Chunk
    graph: Graph
    node: Node
    epoch: int
    entered_at: datetime

    def holds(self, chunk: Chunk | None, facts: ChunkFacts | None) -> bool:
        """Whether the chunk, as ``chunk`` and ``facts`` read it now, still stands at this visit: ``delivering`` on
        the same graph, its newest movement entering this node, at this epoch."""
        return (
            chunk is not None
            and facts is not None
            and chunk.graph_id == self.graph.graph_id
            and facts.delivering_at(self.node.node_id, epoch=self.epoch)
        )


class FlowLineReconciler:
    """One tenant's reconcile, admission, and the turns no task answers for. Every flow write goes through
    :class:`IWriteFlows`, and every chunk write through :class:`IHubStepRefusals`."""

    def __init__(
        self,
        *,
        flows: IWriteFlows,
        facts: IReadChunkFactsRepository,
        record: IReadChunkRecordRepository,
        graphs: IReadManyGraphs,
        artifacts: IReadChunkArtifactsRepository,
        repositories: IReadRepositoryRecordRepository,
        forge_records: IReadForgeRepository,
        projects: IReadProjectRepository,
        links: IReadProjectLinks,
        targets: ChunkTargets,
        capture: ChunkTargetCapture,
        catalogue: HubActionCatalogue,
        refusals: IHubStepRefusals,
        transactions: IHubTransactions,
        lines: FlowLineFactory,
        clock: IClock,
    ) -> None:
        self._flows = flows
        self._transactions = transactions
        self._refusals = refusals
        self._facts = facts
        self._record = record
        self._graphs = graphs
        self._artifacts = artifacts
        self._repositories = repositories
        self._forge_records = forge_records
        self._projects = projects
        self._links = links
        self._targets = targets
        self._capture = capture
        self._catalogue = catalogue
        self._clock = clock
        self._lines = lines

    def reconcile(self, floor: int) -> LineReconciliation:
        """Submit every chunk standing at a hub step with no open submission for its visit, then close every open
        submission at or above ``floor`` whose chunk has left its visit. A submission with an open turn is left to
        that turn's end."""
        open_subs = self._flows.open_submissions_from(floor)
        facts_by_id = self._facts.load_facts_for(self._facts.delivering_chunk_ids())
        in_line = {(sub.chunk_id, sub.node_id, sub.epoch) for sub in open_subs}
        visits = [
            standing
            for standing in self._standing(facts_by_id)
            if (standing.chunk.chunk_id, standing.node.node_id, standing.epoch) not in in_line
        ]
        # One bounded read for every visit about to submit; an actionless visit only escalates, so reads nothing.
        artifacts_by_id = self._artifacts.load_artifacts_for(
            [standing.chunk.chunk_id for standing in visits if standing.node.action is not None]
        )
        submitted = [
            sub
            for standing in visits
            if (
                sub := self._submit_isolated(
                    standing,
                    facts_by_id[standing.chunk.chunk_id],
                    artifacts_by_id.get(standing.chunk.chunk_id, []),
                )
            )
            is not None
        ]
        withdrawn, still_open = self._close_departed(open_subs, facts_by_id)
        arrivals = [sub.arrival for sub in (*still_open, *submitted)]
        return LineReconciliation(
            submitted=len(submitted),
            closed=len(withdrawn),
            floor=min(arrivals) if arrivals else max((sub.arrival + 1 for sub in open_subs), default=floor),
            written=(
                *(fact for sub in submitted for fact in written_on(sub, kind=FlowChangeKind.SUBMITTED)),
                *(fact for closure in withdrawn for fact in closure),
            ),
        )

    def recover_turns(self) -> int:
        """End every open turn ``interrupted`` — it ended with the process that ran it, crashed or shut down. Answers
        how many it ended; a turn already ended writes nothing."""
        return self.end_unanswered(started_before=None, running=frozenset()).ended

    def end_unanswered(self, *, started_before: datetime | None, running: frozenset[str]) -> InterruptedTurns:
        """End ``interrupted`` every open turn not in ``running`` that started before ``started_before`` (every one,
        with ``None``) — each in one transaction with its ``turn-ended`` facts, its ``turn-interrupted`` event, and
        the closure ``withdrawal_for`` answers under its chunk's lock. Answers how many it ended and the flow facts it
        wrote, for the caller to announce: each end commits as its lock is let go."""
        turns = [
            turn
            for turn in self._flows.open_turns()
            if turn.turn_id not in running and (started_before is None or turn.started_at < started_before)
        ]
        if not turns:
            return InterruptedTurns()
        subs = {sub.submission_id: sub for sub in self._flows.open_submissions_from(0)}
        node_names = self._node_names(sorted({sub.chunk_id for sub in subs.values()}))
        now = self._clock.now()
        ends: list[tuple[FlowFactWritten, ...]] = []
        for turn in turns:
            sub = subs.get(turn.submission_id)
            if sub is None:
                event = self._interrupted(turn, None, node_name=None, withdrawal=None)
                written = self._flows.end_turn_interrupted(turn.turn_id, withdrawal=None, event=event, at=now)
            else:
                with self._transactions.begin() as unit:
                    locked = unit.lock_chunks([sub.chunk_id])
                    withdrawal = withdrawal_for(
                        ChunkFacts.or_default(self._facts.load_facts(sub.chunk_id, transaction=locked)), sub
                    )
                    event = self._interrupted(
                        turn, sub, node_name=node_names.get((sub.chunk_id, sub.node_id)), withdrawal=withdrawal
                    )
                    written = self._flows.end_turn(
                        turn.turn_id,
                        outcome=TURN_INTERRUPTED,
                        closure=withdrawal,
                        event=event,
                        at=now,
                        transaction=locked,
                    )
            if written is not None:
                ends.append(written)
        return InterruptedTurns(ended=len(ends), written=tuple(fact for end in ends for fact in end))

    @staticmethod
    def _interrupted(
        turn: Turn, sub: Submission | None, *, node_name: str | None, withdrawal: Withdrawal | None
    ) -> TurnEvent:
        return TurnEvent(
            kind=_EVENT_TURN_INTERRUPTED,
            chunk_id=sub.chunk_id if sub else None,
            node_name=node_name,
            message=f"turn {turn.turn_id} ended interrupted: no running task answers for it",
            detail={
                "turn_id": turn.turn_id,
                "submission_id": turn.submission_id,
                "started_at": iso_utc(turn.started_at),
                "withdrawal": withdrawal,
            },
        )

    def admit(self, floor: int, now: datetime) -> list[AdmittedTurn]:
        """Take a turn, oldest arrival first, for every open submission at or above ``floor`` that is next on every
        flow it holds, judged on one bulk read; each is judged again in its own unit, on its standing re-read under its
        chunk's and its flows' locks, handed the submissions judged ineligible."""
        subs = self._flows.open_submissions_from(floor)
        if not subs:
            return []
        line = self._lines.line(subs, turning=frozenset(turn.submission_id for turn in self._flows.open_turns()))
        passed_over = frozenset(sub.submission_id for sub in subs if not line.eligible(sub, now=now))
        nexts = [sub for sub in subs if line.is_next(sub, now=now)]
        terms = self._candidate_terms(nexts)
        admitted: list[AdmittedTurn] = []
        for sub in nexts:
            if (turn := self._take_turn(sub, passed_over, terms[sub.submission_id])) is not None:
                admitted.append(AdmittedTurn(turn, sub))
        return admitted

    def _take_turn(self, sub: Submission, passed_over: frozenset[str], terms: Sequence[LandingTerms]) -> Turn | None:
        """Start ``sub``'s turn in its own unit, when the standing re-read there lets it take one."""
        return self._in_queue_unit(
            sub,
            lambda standing, locked: (
                self._flows.take_turn(sub.submission_id, terms=terms, at=self._clock.now(), transaction=locked)
                if standing.may_take_turn(passed_over)
                else None
            ),
        )

    def _candidate_terms(self, subs: Sequence[Submission]) -> dict[str, tuple[LandingTerms, ...]]:
        """The terms each submission's repositories would take now, by submission: each held repository's record
        and its position in the chunk's project's order, read fresh. The store writes one only where the visit has
        taken none."""
        if not subs:
            return {}
        records: dict[str, ConfiguredRepository] = {
            record.repository_id: record for record in self._repositories.list_all(include_retired=True)
        }
        chunks = self._record.get_many(sorted({sub.chunk_id for sub in subs}))
        project_ids = [chunk.project_id for chunk in chunks.values()]
        projects = read_landing_projects(project_ids, projects=self._projects, links=self._links)
        candidates: dict[str, tuple[LandingTerms, ...]] = {}
        for sub in subs:
            chunk = chunks.get(sub.chunk_id)
            project_id = chunk.project_id if chunk is not None else None
            positions = projects[project_id].positions
            candidates[sub.submission_id] = tuple(
                LandingTerms.candidate(repository_id, records.get(repository_id), position=positions.get(repository_id))
                for repository_id in sorted({flow.repository_id for flow in sub.flows})
            )
        return candidates

    def escalate_actionless(self) -> int:
        """Escalate every chunk of this tenant standing at a hub node that names no action — the boot step run
        before :meth:`recover_turns`, so a chunk the carry-over left stranded reaches a person without waiting for a
        tick. Answers how many it escalated."""
        chunks = self._record.get_many(self._record.pinned_to_actionless_hub_nodes())
        facts_by_id = self._facts.load_facts_for(list(chunks))
        graphs = self._graphs.get_many(sorted({chunk.graph_id for chunk in chunks.values()}))
        return sum(
            self._escalate_actionless(chunk, facts, graphs.get(chunk.graph_id))
            for chunk_id, chunk in chunks.items()
            if (facts := facts_by_id.get(chunk_id)) is not None
        )

    def _escalate_actionless(self, chunk: Chunk, facts: ChunkFacts, graph: Graph | None) -> bool:
        node = facts.hub_advance_node(graph) if graph is not None else None
        if node is None or node.action is not None or facts.open_escalation() is not None:
            return False
        epoch = facts.latest_epoch() or 0
        if not facts.awaits_exit_from(node, epoch=epoch):
            return False
        return self._refusals.escalate_action_missing(chunk, node, epoch=epoch)

    def _standing(self, facts_by_id: Mapping[str, ChunkFacts]) -> list[_Standing]:
        """Every chunk in ``facts_by_id`` whose newest movement enters a hub node, oldest entry first, the chunk id
        breaking a tie."""
        chunks = self._record.get_many(list(facts_by_id))
        graphs = self._graphs.get_many(sorted({chunk.graph_id for chunk in chunks.values()}))
        standing: list[_Standing] = []
        for chunk_id, facts in facts_by_id.items():
            chunk = chunks.get(chunk_id)
            graph = graphs.get(chunk.graph_id) if chunk is not None else None
            node = _hub_node_of(facts, graph)
            entered_at = _entered_at(facts)
            if chunk is None or graph is None or node is None or entered_at is None:
                continue
            standing.append(_Standing(chunk, graph, node, facts.latest_epoch() or 0, entered_at))
        return sorted(standing, key=lambda s: (s.entered_at, s.chunk.chunk_id))

    def _submit_isolated(
        self, standing: _Standing, facts: ChunkFacts, artifacts: Sequence[StoredArtifact]
    ) -> Submission | None:
        """Submit one visit, logging and skipping it when it raises, so one chunk's failure never holds back the
        rest of the tenant's line. A closed tenant still ends the pass."""
        try:
            if standing.node.action is None:
                self._escalate_actionless(standing.chunk, facts, standing.graph)
                return None
            return self.submit(standing, artifacts)
        except TenantClosed:
            raise
        except Exception:
            _log.exception("flow reconcile skipped a visit", chunk_id=standing.chunk.chunk_id)
            return None

    def submit(self, standing: _Standing, artifacts: Sequence[StoredArtifact]) -> Submission | None:
        """Submit the visit to the flows it holds, or refuse it when it cannot name them — decided on the chunk's
        state re-read under its lock in the writing unit (``bzh:write-reestablishes-read``), where a chunk no longer at
        the visit or a taken generation writes nothing. The unit captures each resolved repository's target the chunk
        has not captured; one captured first with another branch or history submits nothing, and the next pass resolves
        on it."""
        chunk, graph, node, epoch = standing.chunk, standing.graph, standing.node, standing.epoch
        # A visit with no generation left to submit is skipped before it is resolved; the unit decides again.
        if self._generation(chunk.chunk_id, node.node_id, epoch) is None:
            return None
        effective = self._targets.effective(TargetChunk(chunk.chunk_id, chunk.project_id))
        resolved = resolve_visit(
            artifacts,
            action=node.action,
            spec=self._catalogue.get(node.action) if node.action is not None else None,
            project=read_landing_project(chunk.project_id, projects=self._projects, links=self._links),
            minted_at=chunk.minted_at,
            repositories=self._repositories.list_all(include_retired=True),
            forges=self._forge_records.list_all(include_retired=True),
            branches=branches(effective),
        )
        if isinstance(resolved, VisitRefusal):
            self._refusals.refuse(
                chunk,
                graph,
                node,
                epoch=epoch,
                step=resolved.step,
                detail=resolved.detail,
                resolution=resolved.resolution,
            )
            return None
        resources = held_resources(
            resolved.resolution,
            finished_repos(
                artifacts, artifacts, resolved.git_commits.payload(resolved.resolution.qualified, resolved.resolution)
            ),
            resolved.spec,
        )
        with self._transactions.begin() as unit:
            locked = unit.lock_chunks([chunk.chunk_id])
            facts = self._facts.load_facts(chunk.chunk_id, transaction=locked)
            current = self._record.get(chunk.chunk_id, transaction=locked)
            if not standing.holds(current, facts):
                return None
            generation = self._generation(chunk.chunk_id, node.node_id, epoch, transaction=locked)
            if generation is None:
                return None
            used = list(
                {
                    target.record: effective.get(RepositoryId(target.record))
                    or BranchTarget(
                        RepositoryId(target.record), target.base_branch, inherited=True, history=target.history
                    )
                    for target in resolved.resolution.targets
                }.values()
            )
            captured = self._capture.capture(chunk.chunk_id, used, at=self._clock.now(), transaction=locked)
            if any(
                (captured[target.repository_id].base_branch, captured[target.repository_id].history)
                != (target.base_branch, target.history)
                for target in used
            ):
                return None
            return self._flows.submit(
                chunk.chunk_id,
                node_id=node.node_id,
                epoch=epoch,
                generation=generation,
                resources=resources,
                at=self._clock.now(),
                transaction=locked,
            )

    def _generation(
        self, chunk_id: str, node_id: str, epoch: int, *, transaction: Transaction | None = None
    ) -> int | None:
        """The generation the visit submits at: 0 when never submitted, the next when its own turn closed its newest
        ``superseded`` — its resources moved — and ``None`` when that one is open or closed otherwise. Read in
        ``transaction`` when given."""
        latest = self._flows.submission_for_visit(chunk_id, node_id=node_id, epoch=epoch, transaction=transaction)
        if latest is None:
            return 0
        return latest.generation + 1 if latest.closed == TURN_SUPERSEDED else None

    def _close_departed(
        self, open_subs: Sequence[Submission], facts_by_id: Mapping[str, ChunkFacts]
    ) -> tuple[list[tuple[FlowFactWritten, ...]], list[Submission]]:
        """Close each open submission with no open turn whose chunk has left its visit; the ``withdrawn`` facts of
        each closure it wrote, and the submissions it left open."""
        turning = {turn.submission_id for turn in self._flows.open_turns()}
        outside = sorted({sub.chunk_id for sub in open_subs} - facts_by_id.keys())
        facts = {**facts_by_id, **(self._facts.load_facts_for(outside) if outside else {})}
        now = self._clock.now()
        closed: list[tuple[FlowFactWritten, ...]] = []
        still_open: list[Submission] = []
        for sub in open_subs:
            withdrawal = withdrawal_for(ChunkFacts.or_default(facts.get(sub.chunk_id)), sub)
            if sub.submission_id in turning or withdrawal is None:
                still_open.append(sub)
            elif (written := self._close(sub, withdrawal, at=now)) is not None:
                closed.append(written)
        return closed, still_open

    def _close(self, sub: Submission, withdrawal: Withdrawal, *, at: datetime) -> tuple[FlowFactWritten, ...] | None:
        """Close ``sub`` ``withdrawal`` in its own unit, unless the standing re-read there finds a turn open."""
        return self._in_queue_unit(
            sub,
            lambda standing, locked: (
                self._flows.close(sub.submission_id, outcome=withdrawal, at=at, transaction=locked)
                if standing.may_close()
                else None
            ),
        )

    def _in_queue_unit[T](
        self, sub: Submission, act: Callable[[QueueStanding, LockedTransaction], T | None]
    ) -> T | None:
        """Run ``act`` in one unit declaring ``sub``'s chunk and a lock per flow it holds, on its standing re-read
        there. A re-read flow outside the declared keys writes nothing and runs the unit again over the union; a
        submission the re-read does not find writes nothing."""
        keys = frozenset(flow_lock(flow) for flow in sub.flows)
        while True:
            outcome = self._queue_unit_once(sub, keys, act)
            if not isinstance(outcome, _Unlocked):
                return outcome
            keys |= outcome.keys

    def _queue_unit_once[T](
        self,
        sub: Submission,
        keys: frozenset[LockKey],
        act: Callable[[QueueStanding, LockedTransaction], T | None],
    ) -> T | None | _Unlocked:
        """One run of the unit over ``keys``: ``act``'s answer, or — writing nothing — the keys the re-read found
        outside them."""
        with self._transactions.begin() as transaction:
            locked = transaction.lock_set(chunks=[sub.chunk_id], keys=sorted(keys))
            standing = self._flows.queue_standing(sub.submission_id, transaction=locked)
            if standing is None:
                return None
            unlocked = standing.locks() - keys
            if unlocked:
                return _Unlocked(unlocked)
            return act(standing, locked)

    def _node_names(self, chunk_ids: Sequence[str]) -> dict[tuple[str, str], str]:
        """Each named chunk's graph's node names, by ``(chunk_id, node_id)``."""
        return {key: node.name for key, node in self._lines.nodes(chunk_ids).items()}


@domain_model
@dataclass(frozen=True)
class _Unlocked:
    """The flow keys a queue unit's re-read found its submission holding outside the keys it declared."""

    keys: frozenset[LockKey]


def _hub_node_of(facts: ChunkFacts, graph: Graph | None) -> Node | None:
    """The hub node the chunk's newest movement enters on ``graph``, or ``None`` off one."""
    node_id = facts.current_node_id()
    node = graph.node_by_id(node_id) if graph is not None and node_id is not None else None
    return node if node is not None and node.is_hub_command_node else None


def _entered_at(facts: ChunkFacts) -> datetime | None:
    """When the chunk's newest movement was recorded — the instant it entered the node it stands at."""
    instants = [
        *(t.recorded_at for t in facts.transitions),
        *(m.recorded_at for m in facts.migrations),
        *(r.recorded_at for r in facts.restarts),
    ]
    return max(instants, default=None)
