"""Minting a due errand — its planning inputs, read in bulk, and the unit of work that mints its run.

An errand is planned as a hand-started run is: the garden's pure
:func:`~winter_fleet.hub.domain.garden.runs.run.plan_run` refuses in the same order and settles the mode the same way,
over inputs read for a whole due set at once (``bzh:bulk-reconstitution``). The mint itself is one transaction
(``bzh:unit-of-work``): it locks the errand, and the ranking locks a promote takes when its chore promotes, re-reads the
errand's last run under them (``bzh:write-reestablishes-read``), and only then writes the run and, for a promoting
chore, its landing at the tail of the ready queue. Its locks hold the tenant's default urgency too, re-read under them
and written on the run's chunk."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.cadence.errands import Errand, ErrandKey, ErrandRun
from winter_fleet.hub.domain.cadence.model import AttentionFacts
from winter_fleet.hub.domain.cadence.ports import IReadErrandRunsRepository, errand_lock
from winter_fleet.hub.domain.chunk.live_reads import LiveHolderReads
from winter_fleet.hub.domain.chunk.model import Chunk, ErrandMark, HubWorkItem, WorkItemAuthor, WorkRef
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.queue import (
    BACKLOG_RANKING_LOCK,
    READY_RANKING_LOCK,
    IWriteChunkQueueRepository,
    QueueList,
)
from winter_fleet.hub.domain.chunk.ports.record import IWriteChunkRecordRepository
from winter_fleet.hub.domain.chunk.ports.work_refs import work_ref_lock
from winter_fleet.hub.domain.garden.findings.model import FindingSet, IReadFindingSetRepository
from winter_fleet.hub.domain.garden.routines import Routine
from winter_fleet.hub.domain.garden.run_context import IWriteRunContextRepository
from winter_fleet.hub.domain.garden.run_mint import mint_run
from winter_fleet.hub.domain.garden.runs.run import RunPlan, plan_run
from winter_fleet.hub.domain.garden.scopes import Scope
from winter_fleet.hub.domain.graph.model import Graph, IReadGraphRepository
from winter_fleet.hub.domain.kernel.hub_source import RESERVED_HUB_SOURCE_NAME
from winter_fleet.hub.domain.kernel.locks import LockKey
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions, LockedTransaction
from winter_fleet.hub.domain.operations.promote import ready_members
from winter_fleet.hub.domain.operations.queue import (
    TAIL_PLACEMENT,
    read_ranking,
    resolve_landing,
    write_positions,
)
from winter_fleet.hub.domain.projects.model import ProjectId
from winter_fleet.hub.domain.urgency.services import TenantDefault
from winter_fleet.hub.domain.work_items.editing import prepare_mint
from winter_fleet.hub.domain.work_items.ports import IWriteWorkItemRepository


@domain_model
@dataclass(frozen=True)
class ErrandInputs:
    """Everything one errand's run is planned from, already loaded: its routine and scope as they stand, the
    routine's linked scopes, its graph if one resolves, and the pair's delta baseline if one is recorded."""

    routine: Routine
    scope: Scope
    linked: Collection[str]
    graph: Graph | None
    baseline: FindingSet | None


def plan_errand(errand: Errand, inputs: ErrandInputs) -> RunPlan:
    """Plan ``errand``'s run as a hand-started run is planned, its chore's mode requested and its note the charge's
    *This run*; the garden's refusals raise in the garden's order."""
    return plan_run(
        inputs.routine,
        routine_retired=inputs.routine.retired,
        graph=inputs.graph,
        scope=inputs.scope,
        scope_retired=inputs.scope.retired,
        linked=inputs.linked,
        requested_mode=errand.chore.spec.mode,
        baseline=inputs.baseline,
        note=errand.chore.spec.note,
    )


class ErrandPlanning:
    """Read the planning inputs of a set of due errands in bulk: one graph read per graph name and one baseline read
    for the whole set, never a read per errand. The routines, scopes, and links are the facts the errands
    were resolved against."""

    def __init__(self, *, graphs: IReadGraphRepository, finding_sets: IReadFindingSetRepository) -> None:
        self._graphs = graphs
        self._finding_sets = finding_sets

    def inputs(self, due: Sequence[tuple[Errand, AttentionFacts]]) -> dict[ErrandKey, ErrandInputs]:
        """Each of ``due``'s errands, paired with the facts of its cadence's project, keyed by errand; one whose
        routine or scope those facts do not hold has no entry."""
        resolved: list[tuple[Errand, Routine, Scope, AttentionFacts]] = []
        for errand, facts in due:
            routine = facts.routines.get(errand.chore.spec.routine_slug)
            scope = facts.scopes.get(errand.scope_slug)
            if routine is not None and scope is not None:
                resolved.append((errand, routine, scope, facts))
        graphs = self._graphs.get_enabled_by_names(sorted({routine.graph_name for _, routine, _, _ in resolved}))
        newest = self._finding_sets.newest_by_scope_for_routines(
            {(routine.project_id, routine.slug) for _, routine, _, _ in resolved}
        )
        baselines: dict[tuple[str, str], Mapping[str, FindingSet]] = {
            key: {found.scope_slug: found for found in sets} for key, sets in newest.items()
        }
        return {
            errand.key: ErrandInputs(
                routine=routine,
                scope=scope,
                linked=facts.linked.get(routine.routine_id, ()),
                graph=graphs.get(routine.graph_name),
                baseline=baselines.get((routine.project_id, routine.slug), {}).get(scope.slug),
            )
            for errand, routine, scope, facts in resolved
        }


def mint_lock_keys(key: ErrandKey, *, promote: bool, urgencies: Sequence[LockKey], pointer: WorkRef) -> list[LockKey]:
    """The keyed locks an errand's mint takes: its errand's, for a promoting chore both lists' ranking locks, as
    the queue's own promote takes them, ``urgencies`` — the settings' and those of the urgencies its chain names,
    as every mint takes them — and the fresh chunk's ``pointer`` key, which its mint requires. The store takes
    them in canonical order."""
    return [
        errand_lock(key),
        *((READY_RANKING_LOCK, BACKLOG_RANKING_LOCK) if promote else ()),
        *urgencies,
        work_ref_lock(pointer),
    ]


def run_moved(judged: ErrandRun | None, current: ErrandRun | None) -> bool:
    """Whether the errand's last run, re-read under its lock as ``current``, is no longer the ``judged`` one, or is
    unfinished — another mint got there first."""
    if current is None:
        return judged is not None
    return judged is None or current.work_item_id != judged.work_item_id or current.run.unfinished()


@domain_model
@dataclass(frozen=True)
class MintedErrand:
    """What one committed mint changed: the run's work item and chunk, how its mode settled, and whether it landed
    promoted."""

    errand: Errand
    item: HubWorkItem
    chunk: Chunk
    plan: RunPlan
    promoted: bool


class CadenceMint:
    """Mint one due errand's run in a unit of work of its own."""

    def __init__(
        self,
        *,
        items: IWriteWorkItemRepository,
        run_contexts: IWriteRunContextRepository,
        work_refs: LiveHolderReads,
        runs: IReadErrandRunsRepository,
        record: IWriteChunkRecordRepository,
        queue: IWriteChunkQueueRepository,
        facts: IReadChunkFactsRepository,
        transactions: IHubTransactions,
        clock: IClock,
        default: TenantDefault,
    ) -> None:
        self._default = default
        self._items = items
        self._run_contexts = run_contexts
        self._work_refs = work_refs
        self._runs = runs
        self._record = record
        self._queue = queue
        self._facts = facts
        self._transactions = transactions
        self._clock = clock

    def mint(self, errand: Errand, *, judged: ErrandRun | None, inputs: ErrandInputs) -> MintedErrand | None:
        """Mint ``errand``'s run, planned from ``inputs``, unless its last run moved since the pass ``judged`` it —
        then ``None``, with nothing written. A planning refusal raises before anything is allocated; the work ref is
        allocated before the transaction, so a crash between them, or a lost re-read inside it, burns that one ref and
        nothing more.

        One lock declaration takes the errand's lock, the fresh pointer's, and, for a promoting chore, both lists'
        ranking locks, beside the fresh chunk's id, which names no row yet and so contends with nothing but is what
        the promote write requires the unit to lock."""
        plan = plan_errand(errand, inputs)
        routine = inputs.routine
        pointer, draft, at = prepare_mint(
            self._items,
            self._work_refs,
            self._clock,
            RESERVED_HUB_SOURCE_NAME,
            graph=plan.graph,
            project_id=ProjectId(routine.project_id),
            default_model=routine.default_model,
            default_effort=routine.default_effort,
            default_harnesses=routine.default_harnesses,
        )
        promote = errand.chore.spec.promote
        ahead = self._default.ahead(chore=errand.chore.spec.urgency_id, routine=routine.default_urgency_id)
        with self._transactions.begin() as transaction:
            locked = transaction.lock_set(
                chunks=[draft.chunk_id] if promote else [],
                keys=mint_lock_keys(errand.key, promote=promote, urgencies=ahead.lock_keys(), pointer=pointer),
            )
            if run_moved(judged, self._runs.last_runs([errand.key], transaction=locked).get(errand.key)):
                return None
            chunk = draft.mint(self._default.resolve(ahead, locked).urgency_id)
            item = mint_run(
                self._items,
                self._record,
                self._run_contexts,
                pointer=pointer,
                title=plan.title,
                body=plan.charge,
                author=WorkItemAuthor.cadence(errand.cadence_id, errand.chore.chore_id),
                project_id=routine.project_id,
                routine_name=routine.slug,
                scope_slug=inputs.scope.slug,
                run_mode=plan.effective_mode.value,
                at=at,
                chunk=chunk,
                errand=ErrandMark(cadence_id=errand.cadence_id, chore_id=errand.chore.chore_id),
                transaction=locked,
            )
            if promote:
                self._land(chunk, locked)
        return MintedErrand(errand=errand, item=item, chunk=chunk, plan=plan, promoted=promote)

    def _land(self, chunk: Chunk, locked: LockedTransaction) -> None:
        """Promote the fresh ``chunk`` to the ready queue's tail as the queue's own promote lands one."""
        statuses = self._facts.load_live_statuses(transaction=locked)
        candidates = ready_members(self._record, self._facts, statuses=statuses, transaction=locked)
        landing = resolve_landing(
            read_ranking(self._queue, candidates, transaction=locked),
            QueueList.READY,
            candidates,
            chunk_id=chunk.chunk_id,
            placement=TAIL_PLACEMENT,
            statuses=statuses,
        )
        now = self._clock.now()
        if landing.renormalized:
            write_positions(self._queue, QueueList.READY, landing.renormalized, at=now, transaction=locked)
        self._queue.record_promote_with_position(chunk.chunk_id, position=landing.position, at=now, transaction=locked)
