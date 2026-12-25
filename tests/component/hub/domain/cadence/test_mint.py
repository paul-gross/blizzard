"""The errand-runs read and the cadence mint on a production-wired hub (component tier).

The read answers each errand's newest marked run with its closure and its holder — a terminal holder kept, a grouped
run followed into its survivor, a lost holder read as live — and nothing a hand-started run or another chore minted.
The mint plans as a hand-started run plans, re-reads the errand's last run under its lock and writes nothing when it
moved, lands a promoting chore's run at the ready queue's tail beside an operator's promote, and one errand's refusal
leaves another's mint untouched."""

from __future__ import annotations

import threading
from datetime import timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa

from tests.support.acts import person
from tests.support.packaged_graphs import packaged_default_yaml
from tests.support.scaffolding import HubHarness, build_hub, count_queries, default_project, hub_scoped, project_record
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.run_mode import RunMode
from winter_fleet.foundation.work_items import WorkItemClosure
from winter_fleet.hub.domain.cadence.errands import Errand, ErrandRun, RunOutcome, errands
from winter_fleet.hub.domain.cadence.mint import CadenceMint, ErrandPlanning, MintedErrand
from winter_fleet.hub.domain.cadence.model import AttentionFacts, Cadence, CadenceShape, ChoreShape
from winter_fleet.hub.domain.cadence.services import CadenceAttention, CadenceAuthoring
from winter_fleet.hub.domain.chunk.model import Chunk, ErrandMark, WorkItemAuthor, WorkItemAuthorKind
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.queue import IReadChunkQueueRepository
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.config.changes import ChangeContext, Door
from winter_fleet.hub.domain.garden.routines import (
    IReadRoutineRepository,
    IReadRoutineScopeRepository,
    Routine,
    RoutineAuthoring,
    RoutineLifecycle,
    RoutineScopeMembership,
)
from winter_fleet.hub.domain.garden.run_context import IReadRunContextRepository
from winter_fleet.hub.domain.garden.runs.run import RoutineRetiredError, RunService
from winter_fleet.hub.domain.garden.scopes import IReadScopeRepository, Scope, ScopeRegistry, ScopeSlug
from winter_fleet.hub.domain.graph.authoring import DefaultGraphService
from winter_fleet.hub.domain.graph.model import IReadGraphRepository
from winter_fleet.hub.domain.operations.delete import DeleteService
from winter_fleet.hub.domain.operations.promote import PromoteService
from winter_fleet.hub.domain.operations.queue import GroupService
from winter_fleet.hub.domain.operations.stop import StopService
from winter_fleet.hub.graphs import PACKAGED as PACKAGED_GRAPHS
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal.errand_runs_store import ErrandRunsStore

_CTX = ChangeContext(actor="operator", door=Door.API)


@pytest.fixture
def hub(tmp_path: Path) -> HubHarness:
    return build_hub(tmp_path)


def _routine(
    hub: HubHarness,
    slug: str,
    *linked: str,
    model: list[str] | None = None,
    effort: str | None = None,
    harnesses: list[str] | None = None,
) -> Routine:
    graph = hub.default_adapter(DefaultGraphService).ensure_default(
        PACKAGED_GRAPHS.default.doc, definition_yaml=packaged_default_yaml()
    )
    project = project_record(hub, default_project(hub.engine))
    routine = hub.default_adapter(RoutineAuthoring).create(
        project=project,
        ctx=_CTX,
        slug=slug,
        graph_name=graph.name,
        default_scope_slug=ScopeSlug.parse(slug),
        default_model=model,
        default_effort=effort,
        default_harnesses=harnesses,
    )
    for scope_slug in linked:
        scope = hub.default_adapter(ScopeRegistry).ensure(project, ScopeSlug.parse(scope_slug), _CTX)
        routine = hub.default_adapter(RoutineScopeMembership).link(routine, scope, _CTX)
    return routine


def _cadence(hub: HubHarness, *chores: ChoreShape) -> Cadence:
    return hub.default_adapter(CadenceAuthoring).create(
        CadenceShape(slug="nightly", spacing="1h", chores=chores),
        project=project_record(hub, default_project(hub.engine)),
        ctx=_CTX,
        may_admit=True,
    )


def _facts(hub: HubHarness, cadence: Cadence) -> AttentionFacts:
    attention = CadenceAttention(
        routines=hub.default_adapter(IReadRoutineRepository),
        routine_scopes=hub.default_adapter(IReadRoutineScopeRepository),
        scopes=hub.default_adapter(IReadScopeRepository),
        graphs=hub.default_adapter(IReadGraphRepository),
    )
    return attention.facts([cadence])[cadence.project_id]


def _errands(hub: HubHarness, cadence: Cadence) -> dict[tuple[str, str], Errand]:
    return {(errand.chore.spec.key, errand.scope_slug): errand for errand in errands(cadence, _facts(hub, cadence))}


def _mint(hub: HubHarness, cadence: Cadence, errand: Errand, *, judged: ErrandRun | None = None) -> MintedErrand:
    minted = _try_mint(hub, cadence, errand, judged=judged)
    assert minted is not None
    return minted


def _try_mint(hub: HubHarness, cadence: Cadence, errand: Errand, *, judged: ErrandRun | None) -> MintedErrand | None:
    inputs = hub.default_adapter(ErrandPlanning).inputs([(errand, _facts(hub, cadence))])
    return hub.default_adapter(CadenceMint).mint(errand, judged=judged, inputs=inputs[errand.key])


def _last(hub: HubHarness, errand: Errand) -> ErrandRun | None:
    return hub.default_adapter(ErrandRunsStore).last_runs([errand.key]).get(errand.key)


def _chunk(hub: HubHarness, chunk_id: str) -> Chunk:
    chunk = hub.default_adapter(IReadChunkRecordRepository).get(chunk_id)
    assert chunk is not None
    return chunk


def _status(hub: HubHarness, chunk_id: str) -> ChunkStatus:
    facts = hub.default_adapter(IReadChunkFactsRepository).load_facts(chunk_id)
    assert facts is not None
    return facts.status()


def _work_items(hub: HubHarness) -> int:
    with hub.engine.connect() as conn:
        return conn.execute(hub_scoped(sa.select(sa.func.count()).select_from(s.work_items))).scalar_one()


# --- the errand-runs read ---


def test_an_errand_never_run_has_no_last_run_and_others_runs_are_not_its(hub: HubHarness) -> None:
    routine = _routine(hub, "sweep", "runner")
    cadence = _cadence(hub, ChoreShape("every", "sweep", scopes="all"), ChoreShape("one", "sweep", scopes=["runner"]))
    found = _errands(hub, cadence)
    scope = hub.default_adapter(IReadScopeRepository).get(routine.project_id, "runner")
    assert scope is not None
    hub.default_adapter(RunService).run(
        routine, scope=scope, mode=RunMode.FULL, note=None, author=WorkItemAuthor.user("u")
    )
    _mint(hub, cadence, found[("one", "runner")])

    assert _last(hub, found[("every", "runner")]) is None
    assert _last(hub, found[("every", "sweep")]) is None
    assert _last(hub, found[("one", "runner")]) is not None


def test_the_newest_marked_run_is_the_last_and_a_stopped_holder_settles_it(hub: HubHarness) -> None:
    _routine(hub, "sweep")
    cadence = _cadence(hub, ChoreShape("plain", "sweep"))
    (errand,) = _errands(hub, cadence).values()
    first = _mint(hub, cadence, errand)
    stopped_at = hub.clock.now()
    hub.default_adapter(StopService).stop(_chunk(hub, first.chunk.chunk_id), by=person("operator"))

    settled = _last(hub, errand)
    assert settled is not None
    assert settled.work_item_id == first.item.work_item_id
    assert settled.run.outcome() is RunOutcome.CANCELLED
    assert settled.run.holder is not None
    assert settled.run.holder.completed_at == stopped_at

    hub.clock.advance(timedelta(hours=2))
    second = _mint(hub, cadence, errand, judged=settled)
    newest = _last(hub, errand)
    assert newest is not None
    assert newest.work_item_id == second.item.work_item_id
    assert newest.run.minted_at == hub.clock.now()
    assert newest.run.unfinished()


def test_a_deleted_run_reads_withdrawn_and_a_lost_holder_reads_live(hub: HubHarness) -> None:
    _routine(hub, "sweep", "runner")
    cadence = _cadence(hub, ChoreShape("every", "sweep", scopes="all"))
    found = _errands(hub, cadence)
    deleted = _mint(hub, cadence, found[("every", "sweep")])
    lost = _mint(hub, cadence, found[("every", "runner")])
    hub.default_adapter(DeleteService).delete(_chunk(hub, deleted.chunk.chunk_id), by=person("operator"))
    with hub.engine.begin() as conn:
        conn.execute(
            hub_scoped(sa.delete(s.chunk_work_refs).where(s.chunk_work_refs.c.chunk_id == lost.chunk.chunk_id))
        )

    withdrawn = _last(hub, found[("every", "sweep")])
    unresolved = _last(hub, found[("every", "runner")])

    assert withdrawn is not None
    assert withdrawn.run.closure is WorkItemClosure.WITHDRAWN
    assert withdrawn.run.outcome() is RunOutcome.CANCELLED
    assert unresolved is not None
    assert unresolved.run.holder is None
    assert unresolved.run.outcome() is RunOutcome.LIVE


def test_runs_grouped_into_one_chunk_each_read_the_survivor_until_it_settles(hub: HubHarness) -> None:
    _routine(hub, "sweep", "runner")
    cadence = _cadence(hub, ChoreShape("every", "sweep", scopes="all", promote=False))
    found = _errands(hub, cadence)
    survivor = _mint(hub, cadence, found[("every", "sweep")])
    folded = _mint(hub, cadence, found[("every", "runner")])
    hub.default_adapter(GroupService).group(survivor.chunk.chunk_id, [folded.chunk.chunk_id], by=person())

    runs = hub.default_adapter(ErrandRunsStore).last_runs([errand.key for errand in found.values()])
    assert {run.work_item_id for run in runs.values()} == {survivor.item.work_item_id, folded.item.work_item_id}
    assert all(run.run.unfinished() for run in runs.values())

    hub.default_adapter(StopService).stop(_chunk(hub, survivor.chunk.chunk_id), by=person("operator"))
    runs = hub.default_adapter(ErrandRunsStore).last_runs([errand.key for errand in found.values()])
    assert [run.run.outcome() for run in runs.values()] == [RunOutcome.CANCELLED, RunOutcome.CANCELLED]


def test_an_all_chores_errand_joins_when_its_scope_was_linked(hub: HubHarness) -> None:
    routine = _routine(hub, "sweep")
    cadence = _cadence(hub, ChoreShape("every", "sweep", scopes="all"))
    hub.clock.advance(timedelta(days=1))
    project = project_record(hub, routine.project_id)
    later = hub.default_adapter(ScopeRegistry).ensure(project, ScopeSlug.parse("later"), _CTX)
    hub.default_adapter(RoutineScopeMembership).link(routine, later, _CTX)

    found = _errands(hub, cadence)

    assert found[("every", "sweep")].joined_at == cadence.chores[0].scopes_set_at
    assert found[("every", "later")].joined_at == hub.clock.now()


# --- the mint ---


def test_a_mint_plans_as_a_hand_run_and_marks_its_run_promoted_or_held(hub: HubHarness) -> None:
    _routine(hub, "sweep", "runner")
    cadence = _cadence(
        hub,
        ChoreShape("every", "sweep", scopes="all", mode="delta", note="look closely"),
        ChoreShape("held", "sweep", scopes=["runner"], promote=False),
    )
    found = _errands(hub, cadence)
    promoted = _mint(hub, cadence, found[("every", "runner")])
    held = _mint(hub, cadence, found[("held", "runner")])

    assert promoted.promoted
    assert promoted.plan.downgraded
    assert promoted.item.title == "sweep run (full)"
    assert promoted.item.body.endswith("This run\nlook closely")
    assert promoted.item.author.kind is WorkItemAuthorKind.CADENCE
    assert _status(hub, promoted.chunk.chunk_id) is ChunkStatus.READY
    assert not held.promoted
    assert _status(hub, held.chunk.chunk_id) is ChunkStatus.NOT_READY
    context = hub.default_adapter(IReadRunContextRepository).for_chunk(_chunk(hub, held.chunk.chunk_id))
    assert context is not None
    assert context.errand == ErrandMark(cadence_id=cadence.cadence_id, chore_id=cadence.chores[1].chore_id)


def test_a_minted_chunk_inherits_the_routines_model_effort_and_harness_defaults(hub: HubHarness) -> None:
    _routine(hub, "sweep", model=["opus"], effort="high", harnesses=["claude_code", "codex"])
    cadence = _cadence(hub, ChoreShape("every", "sweep"))
    errand = next(iter(_errands(hub, cadence).values()))

    chunk = _chunk(hub, _mint(hub, cadence, errand).chunk.chunk_id)

    assert chunk.default_model == ["opus"]
    assert chunk.default_effort == "high"
    assert chunk.default_harnesses == ["claude_code", "codex"]


def test_a_mint_whose_errand_moved_since_it_was_judged_writes_nothing(hub: HubHarness) -> None:
    _routine(hub, "sweep")
    cadence = _cadence(hub, ChoreShape("plain", "sweep"))
    (errand,) = _errands(hub, cadence).values()
    won = _mint(hub, cadence, errand)
    before = _work_items(hub)

    assert _try_mint(hub, cadence, errand, judged=None) is None
    assert _try_mint(hub, cadence, errand, judged=_last(hub, errand)) is None

    assert _work_items(hub) == before
    newest = _last(hub, errand)
    assert newest is not None
    assert newest.work_item_id == won.item.work_item_id


def test_two_passes_racing_one_errand_mint_it_once(hub: HubHarness) -> None:
    _routine(hub, "sweep")
    cadence = _cadence(hub, ChoreShape("plain", "sweep"))
    (errand,) = _errands(hub, cadence).values()
    inputs = hub.default_adapter(ErrandPlanning).inputs([(errand, _facts(hub, cadence))])[errand.key]
    start = threading.Barrier(2)
    outcomes: list[MintedErrand | None] = []

    def race() -> None:
        start.wait()
        outcomes.append(hub.default_adapter(CadenceMint).mint(errand, judged=None, inputs=inputs))

    passes = [threading.Thread(target=race) for _ in range(2)]
    for each in passes:
        each.start()
    for each in passes:
        each.join()

    assert sorted(outcome is None for outcome in outcomes) == [False, True]
    assert _work_items(hub) == 1


def test_one_errands_refusal_leaves_anothers_mint_untouched(hub: HubHarness) -> None:
    retiring = _routine(hub, "retiring")
    _routine(hub, "kept")
    cadence = _cadence(hub, ChoreShape("a", "retiring"), ChoreShape("b", "kept"))
    found = _errands(hub, cadence)
    hub.default_adapter(RoutineLifecycle).retire(retiring, _CTX, by="operator")
    before = _work_items(hub)

    with pytest.raises(RoutineRetiredError):
        _try_mint(hub, cadence, found[("a", "retiring")], judged=None)
    minted = _mint(hub, cadence, found[("b", "kept")])

    assert _work_items(hub) == before + 1
    assert _status(hub, minted.chunk.chunk_id) is ChunkStatus.READY


def test_a_promoting_mint_and_an_operator_promote_each_land_at_their_own_tail(hub: HubHarness) -> None:
    _routine(hub, "sweep", "runner")
    cadence = _cadence(hub, ChoreShape("every", "sweep", scopes="all"))
    found = _errands(hub, cadence)
    hand = hub.default_adapter(RunService).run(
        _routine(hub, "other"),
        scope=_scope(hub, "other"),
        mode=RunMode.FULL,
        note=None,
        author=WorkItemAuthor.user("u"),
    )
    first = _mint(hub, cadence, found[("every", "sweep")])
    hub.default_adapter(PromoteService).promote(_chunk(hub, hand.chunk_id), by=person())
    last = _mint(hub, cadence, found[("every", "runner")])

    positions = hub.default_adapter(IReadChunkQueueRepository).queue_positions(
        [first.chunk.chunk_id, hand.chunk_id, last.chunk.chunk_id]
    )
    assert positions[first.chunk.chunk_id] < positions[hand.chunk_id] < positions[last.chunk.chunk_id]


def _scope(hub: HubHarness, slug: str) -> Scope:
    scope = hub.default_adapter(IReadScopeRepository).get(default_project(hub.engine), slug)
    assert scope is not None
    return scope


def test_errand_planning_reads_every_baseline_in_one_read(tmp_path: Path) -> None:
    def planning_cost(routines: int) -> tuple[int, int]:
        (tmp_path / f"r{routines}").mkdir()
        hub = build_hub(tmp_path / f"r{routines}")
        slugs = [f"sweep-{n}" for n in range(routines)]
        for slug in slugs:
            _routine(hub, slug)
        cadence = _cadence(hub, *(ChoreShape(f"chore-{slug}", slug) for slug in slugs))
        facts = _facts(hub, cadence)
        due = [(errand, facts) for errand in errands(cadence, facts)]
        planning = hub.default_adapter(ErrandPlanning)
        found = planning.inputs(due)
        assert len(found) == len(due) == routines
        return len(due), count_queries(hub.engine, lambda: planning.inputs(due))

    (_, one), (_, three) = planning_cost(1), planning_cost(3)

    assert one == three
