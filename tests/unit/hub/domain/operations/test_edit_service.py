"""EditService (unit tier) — a chunk's graph/model/intended-migration edit, facts only.

A fake stands in for the store — every unimplemented seam raises loudly if called
(``bzh:domain-core``). The lock's cross-service race atomicity is proven at the
component tier (``tests/component/hub/api/test_chunks_edit_claim_race.py``), not here."""

from __future__ import annotations

from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, cast

import pytest

from tests.support.acts import RecordedActs, person
from tests.support.scaffolding import make_graph
from tests.support.urgency import urgency
from winter_fleet.foundation.chunk_migration import MigrationMode
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.node_steps import Executor, JudgedBy, SessionMode
from winter_fleet.hub.domain.chunk.errors import ChunkNotFound
from winter_fleet.hub.domain.chunk.model import (
    Chunk,
    ChunkFacts,
    EscalationFact,
    IntendedMigration,
    PauseFact,
    QuestionFact,
    RouteCreatedFact,
    RouteReleasedFact,
    TransitionFact,
)
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.record import IWriteChunkRecordRepository
from winter_fleet.hub.domain.graph.harnesses import InvalidHarnesses
from winter_fleet.hub.domain.graph.model import RESERVED_TERMINAL, IReadGraphRepository, Node, TargetGraphRetired
from winter_fleet.hub.domain.kernel.locks import LockKey
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions, LockedTransaction, Transaction
from winter_fleet.hub.domain.kernel.unset import UNSET
from winter_fleet.hub.domain.operations.edit import (
    ChunkAlreadyMoved,
    ChunkEdit,
    ChunkNotEditable,
    EditService,
    ForcedNodeUnknown,
    MigrationTargetIsCurrentPin,
    is_graph_editable,
)
from winter_fleet.hub.domain.urgency.model import Urgency, UrgencyId, UrgencyRetired, UrgencyUnknown
from winter_fleet.hub.domain.urgency.ports import IReadUrgencyRepository, urgency_lock

_T0 = datetime(2026, 1, 1, tzinfo=UTC)
_CHUNK = Chunk(chunk_id="chk_1", graph_id="gr_1", work_refs=[], minted_at=_T0)
_TARGET_GRAPH = make_graph("gr_2", "alt", entry_node_id="nd_1", created_at=_T0)


def _named_node(node_id: str, name: str) -> Node:
    return Node(
        node_id=node_id,
        graph_id="gr_2",
        name=name,
        executor=Executor.RUNNER,
        prompt="do the work",
        checks=[],
        produces=[],
        session=SessionMode.RESUME,
        judged_by=JudgedBy.WORKER,
        retries_max=None,
        retries_exhausted=None,
    )


_TARGET_GRAPH_WITH_BUILD = make_graph(
    "gr_2", "alt", entry_node_id="nd_1", nodes=[_named_node("nd_1", "build")], created_at=_T0
)


@dataclass
class _FakeChunkRepo:
    """Only ``load_facts``/``get``/``set_graph``/``set_defaults``/
    ``set_intended_migration``/``set_urgency`` are live; anything else is a bug. Not typed
    against its Protocols directly — callers wrap an instance in
    :func:`_as_record`/:func:`_as_facts` instead."""

    facts: ChunkFacts | None
    #: The locked unit's own ``get`` read — defaults to the chunk under edit itself
    #: (the ordinary, non-racing case); a test proving the stale-caller-vs-locked-read
    #: distinction overrides it with a freshly-diverged record. ``None`` means gone under
    #: the lock, matching a real handle's post-deletion/-fold answer.
    current: Chunk | None = _CHUNK
    graphs_set: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
    defaults_set: list[tuple[str, list[str], str | None, list[str]]] = field(
        default_factory=list[tuple[str, list[str], str | None, list[str]]]
    )
    intended_migrations_set: list[tuple[str, IntendedMigration | None]] = field(
        default_factory=list[tuple[str, IntendedMigration | None]]
    )
    urgencies_set: list[tuple[str, UrgencyId]] = field(default_factory=list[tuple[str, UrgencyId]])
    #: The keys each ``locked`` call declared beside the row.
    keys_locked: list[list[LockKey]] = field(default_factory=list[list[LockKey]])

    def load_facts(self, chunk_id: str, *, transaction: Transaction | None = None) -> ChunkFacts | None:
        return self.facts

    def get(self, chunk_id: str, *, transaction: Transaction | None = None) -> Chunk | None:
        return self.current

    def set_graph(self, chunk_id: str, *, graph_id: str, transaction: LockedTransaction) -> None:
        self.graphs_set.append((chunk_id, graph_id))

    def set_defaults(
        self,
        chunk_id: str,
        *,
        default_model: list[str],
        default_effort: str | None,
        default_harnesses: list[str],
        transaction: LockedTransaction,
    ) -> None:
        self.defaults_set.append((chunk_id, default_model, default_effort, default_harnesses))

    def set_intended_migration(
        self, chunk_id: str, *, intended: IntendedMigration | None, transaction: LockedTransaction
    ) -> None:
        self.intended_migrations_set.append((chunk_id, intended))

    def set_urgency(self, chunk_id: str, *, urgency_id: UrgencyId, transaction: LockedTransaction) -> None:
        self.urgencies_set.append((chunk_id, urgency_id))

    def __getattr__(self, name: str) -> Any:
        raise NotImplementedError(f"EditService should not touch {name!r}")


@dataclass
class _FakeUnit:
    """``lock_set`` records the keys declared beside the row on the backing ``repo``."""

    repo: _FakeChunkRepo

    def lock_set(self, *, chunks: Sequence[str] = (), keys: Sequence[LockKey] = ()) -> LockedTransaction:
        self.repo.keys_locked.append(list(keys))
        return cast(LockedTransaction, object())


@dataclass
class _FakeTransactions:
    repo: _FakeChunkRepo

    @contextmanager
    def begin(self) -> Generator[Transaction]:
        yield cast(Transaction, _FakeUnit(self.repo))


def _as_record(repo: _FakeChunkRepo) -> IWriteChunkRecordRepository:
    """Assert the fake satisfies the Protocol EditService depends on (see module docstring)."""
    return cast(IWriteChunkRecordRepository, repo)


def _as_facts(repo: _FakeChunkRepo) -> IReadChunkFactsRepository:
    """Assert the fake satisfies the Protocol EditService depends on (see module docstring)."""
    return cast(IReadChunkFactsRepository, repo)


@dataclass
class _FakeGraphRepo:
    """Only ``is_retired`` is live; anything else is a bug (see module docstring)."""

    retired: frozenset[str] = frozenset()

    def is_retired(self, graph_id: str, *, transaction: Transaction | None = None) -> bool:
        return graph_id in self.retired

    def __getattr__(self, name: str) -> Any:
        raise NotImplementedError(f"EditService should not touch {name!r}")


def _as_read_graph_repo(repo: _FakeGraphRepo) -> IReadGraphRepository:
    """Assert the fake satisfies the Protocol EditService depends on (see module docstring)."""
    return cast(IReadGraphRepository, repo)


@dataclass
class _FakeUrgencyRepo:
    """Only ``get`` is live: the urgencies as the edit's lock re-reads them."""

    held: dict[UrgencyId, Urgency] = field(default_factory=dict[UrgencyId, Urgency])

    def get(self, urgency_id: UrgencyId, *, transaction: Transaction | None = None) -> Urgency | None:
        return self.held.get(urgency_id)

    def __getattr__(self, name: str) -> Any:
        raise NotImplementedError(f"EditService should not touch {name!r}")


def _service(
    repo: _FakeChunkRepo,
    graphs: _FakeGraphRepo | None = None,
    urgencies: _FakeUrgencyRepo | None = None,
    *,
    acts: RecordedActs | None = None,
) -> EditService:
    """Build an ``EditService`` over ``repo`` with a fresh, single-test row lock (see
    module docstring — the shared-lock race is proven at the component tier).
    ``graphs`` defaults to a fake reporting no graph retired."""
    return EditService(
        record=_as_record(repo),
        graphs=_as_read_graph_repo(graphs or _FakeGraphRepo()),
        facts=_as_facts(repo),
        transactions=cast(IHubTransactions, _FakeTransactions(repo)),
        urgencies=cast(IReadUrgencyRepository, urgencies or _FakeUrgencyRepo()),
        acts=acts or RecordedActs(),
        clock=FixedClock(datetime(2026, 1, 1, tzinfo=UTC)),
    )


def _not_ready_facts() -> ChunkFacts:
    return ChunkFacts(minted=True)


def _ready_facts() -> ChunkFacts:
    return ChunkFacts(minted=True, promoted=True)


def _running_facts() -> ChunkFacts:
    return ChunkFacts(minted=True, promoted=True, routes_created=[RouteCreatedFact(created_at=_T0)])


def _waiting_on_human_facts() -> ChunkFacts:
    return ChunkFacts(
        minted=True,
        promoted=True,
        routes_created=[RouteCreatedFact(created_at=_T0)],
        questions=[QuestionFact(question_id="qn_1", asked_at=_T0, answered=False)],
    )


def _needs_human_facts() -> ChunkFacts:
    return ChunkFacts(
        minted=True,
        promoted=True,
        routes_created=[RouteCreatedFact(created_at=_T0)],
        escalations=[EscalationFact(epoch=1, recorded_at=_T0)],
    )


def _paused_facts() -> ChunkFacts:
    return ChunkFacts(
        minted=True,
        promoted=True,
        routes_created=[RouteCreatedFact(created_at=_T0)],
        pauses=[PauseFact(paused=True, set_at=_T0, set_by="alice")],
    )


def _delivering_facts() -> ChunkFacts:
    return ChunkFacts(
        minted=True,
        promoted=True,
        transitions=[
            TransitionFact(to_node_id="nd_deliver", to_node_executor=Executor.HUB, epoch=1, recorded_at=_T0),
        ],
    )


def _stopped_facts() -> ChunkFacts:
    return ChunkFacts(minted=True, stopped=True)


def _done_facts() -> ChunkFacts:
    return ChunkFacts(
        minted=True,
        delivery_landed=True,
        transitions=[
            TransitionFact(to_node_id=RESERVED_TERMINAL, to_node_executor=Executor.HUB, epoch=1, recorded_at=_T0),
        ],
    )


# --- set_graph / set_defaults — thin wrappers over edit(). ---


def test_set_graph_writes_on_a_not_ready_chunk() -> None:
    repo = _FakeChunkRepo(facts=_not_ready_facts())
    service = _service(repo)

    service.set_graph(_CHUNK, graph=_TARGET_GRAPH, by=person())

    assert repo.graphs_set == [("chk_1", "gr_2")]


def test_set_defaults_writes_on_a_not_ready_chunk() -> None:
    repo = _FakeChunkRepo(facts=_not_ready_facts())
    service = _service(repo)

    service.set_defaults(_CHUNK, default_model=["blizzard:basic"], default_effort="medium", by=person())

    assert repo.defaults_set == [("chk_1", ["blizzard:basic"], "medium", [])]


def test_set_defaults_also_writes_default_harnesses() -> None:
    repo = _FakeChunkRepo(facts=_not_ready_facts())
    service = _service(repo)

    service.set_defaults(
        _CHUNK,
        default_model=["blizzard:basic"],
        default_effort="medium",
        default_harnesses=["claude_code"],
        by=person(),
    )

    assert repo.defaults_set == [("chk_1", ["blizzard:basic"], "medium", ["claude_code"])]


@pytest.mark.parametrize("entries", [["  "], ["claude_code", " claude_code "]])
def test_direct_edit_refuses_invalid_harnesses_without_writing(entries: list[str]) -> None:
    repo = _FakeChunkRepo(facts=_ready_facts())

    with pytest.raises(InvalidHarnesses):
        _service(repo).edit(_CHUNK, ChunkEdit(default_model=["blizzard:basic"], default_harnesses=entries), by=person())

    assert repo.defaults_set == []


def test_direct_edit_normalizes_harnesses_before_writing() -> None:
    repo = _FakeChunkRepo(facts=_ready_facts())

    _service(repo).edit(_CHUNK, ChunkEdit(default_harnesses=[" claude_code ", "codex"]), by=person())

    assert repo.defaults_set == [("chk_1", [], None, ["claude_code", "codex"])]


def test_set_defaults_omitting_default_harnesses_leaves_it_at_its_current_value() -> None:
    """Omitted (the default) is UNSET, not a clear — distinct from an explicit ``[]``."""
    chunk = Chunk(chunk_id="chk_1", graph_id="gr_1", work_refs=[], minted_at=_T0, default_harnesses=["claude_code"])
    repo = _FakeChunkRepo(facts=_not_ready_facts(), current=chunk)
    service = _service(repo)

    service.set_defaults(chunk, default_model=["blizzard:basic"], default_effort="medium", by=person())

    assert repo.defaults_set == [("chk_1", ["blizzard:basic"], "medium", ["claude_code"])]


def test_set_graph_writes_on_a_ready_unclaimed_chunk() -> None:
    """A promoted-but-unclaimed chunk is still editable."""
    repo = _FakeChunkRepo(facts=_ready_facts())
    service = _service(repo)

    service.set_graph(_CHUNK, graph=_TARGET_GRAPH, by=person())

    assert repo.graphs_set == [("chk_1", "gr_2")]


def test_set_defaults_writes_on_a_ready_unclaimed_chunk() -> None:
    """A promoted-but-unclaimed chunk is still editable."""
    repo = _FakeChunkRepo(facts=_ready_facts())
    service = _service(repo)

    service.set_defaults(_CHUNK, default_model=["blizzard:basic"], default_effort="medium", by=person())

    assert repo.defaults_set == [("chk_1", ["blizzard:basic"], "medium", [])]


@pytest.mark.parametrize(
    "facts_factory",
    [_running_facts, _waiting_on_human_facts, _needs_human_facts, _stopped_facts, _done_facts],
    ids=["running", "waiting_on_human", "needs_human", "stopped", "done"],
)
def test_set_graph_refuses_every_status_once_claimed(facts_factory: Callable[[], ChunkFacts]) -> None:
    repo = _FakeChunkRepo(facts=facts_factory())
    service = _service(repo)

    with pytest.raises(ChunkNotEditable):
        service.set_graph(_CHUNK, graph=_TARGET_GRAPH, by=person())

    assert repo.graphs_set == []


@pytest.mark.parametrize(
    "facts_factory",
    [_running_facts, _waiting_on_human_facts, _needs_human_facts, _stopped_facts, _done_facts],
    ids=["running", "waiting_on_human", "needs_human", "stopped", "done"],
)
def test_set_defaults_refuses_every_status_once_claimed(facts_factory: Callable[[], ChunkFacts]) -> None:
    repo = _FakeChunkRepo(facts=facts_factory())
    service = _service(repo)

    with pytest.raises(ChunkNotEditable):
        service.set_defaults(_CHUNK, default_model=["blizzard:basic"], default_effort=None, by=person())

    assert repo.defaults_set == []


def test_refusal_carries_the_offending_field_and_status_on_the_exception() -> None:
    repo = _FakeChunkRepo(facts=_running_facts())
    service = _service(repo)

    with pytest.raises(ChunkNotEditable) as excinfo:
        service.set_defaults(_CHUNK, default_model=["blizzard:basic"], default_effort=None, by=person())

    assert excinfo.value.status is ChunkStatus.RUNNING
    assert excinfo.value.chunk_id == "chk_1"
    assert excinfo.value.field == "default_model"
    assert "running" in str(excinfo.value)
    assert "chk_1" in str(excinfo.value)
    assert "default_model" in str(excinfo.value)


def test_set_graph_holds_the_locked_transaction_across_its_check_and_write() -> None:
    """``EditService`` must take the row lock it was constructed with around
    its whole check-then-act, not a private one, so the composition root can serialize
    it against ``ClaimService``'s own CAS."""
    repo = _FakeChunkRepo(facts=_ready_facts())
    calls: list[str] = []

    class _SpyTransactions(_FakeTransactions):
        @contextmanager
        def begin(self) -> Generator[Transaction]:
            calls.append("acquire")
            try:
                yield cast(Transaction, _FakeUnit(repo))
            finally:
                calls.append("release")

    service = EditService(
        record=_as_record(repo),
        graphs=_as_read_graph_repo(_FakeGraphRepo()),
        facts=_as_facts(repo),
        transactions=cast(IHubTransactions, _SpyTransactions(repo)),
        urgencies=cast(IReadUrgencyRepository, _FakeUrgencyRepo()),
        acts=RecordedActs(),
        clock=FixedClock(datetime(2026, 1, 1, tzinfo=UTC)),
    )

    service.set_graph(_CHUNK, graph=_TARGET_GRAPH, by=person())

    assert calls == ["acquire", "release"]
    # The write happened inside the acquire/release pair, not before or after it.
    assert repo.graphs_set == [("chk_1", "gr_2")]


def test_set_graph_refuses_a_retired_target_on_an_editable_chunk() -> None:
    repo = _FakeChunkRepo(facts=_ready_facts())
    service = _service(repo, graphs=_FakeGraphRepo(retired=frozenset({"gr_2"})))

    with pytest.raises(TargetGraphRetired) as excinfo:
        service.set_graph(_CHUNK, graph=_TARGET_GRAPH, by=person())

    assert excinfo.value.graph_id == "gr_2"
    assert repo.graphs_set == []


def _detached_after_running_facts() -> ChunkFacts:
    """Detached back to ``ready`` mid-graph — route released, still standing on ``nd_9``."""
    return ChunkFacts(
        minted=True,
        promoted=True,
        routes_created=[RouteCreatedFact(created_at=_T0)],
        routes_released=[RouteReleasedFact(released_at=_T0, seq=1)],
        transitions=[
            TransitionFact(to_node_id="nd_9", to_node_executor=Executor.RUNNER, epoch=1, recorded_at=_T0),
        ],
    )


def test_set_graph_refuses_a_ready_chunk_that_has_already_moved() -> None:
    """`bzh:migration-not-transition` — a chunk that has run re-pins only by migration.
    Detaching it returns it to ``ready``, so the status window alone would admit the edit
    and strand the chunk on a node its new pin does not contain."""
    repo = _FakeChunkRepo(facts=_detached_after_running_facts())
    service = _service(repo)

    with pytest.raises(ChunkAlreadyMoved) as excinfo:
        service.set_graph(_CHUNK, graph=_TARGET_GRAPH, by=person())

    assert excinfo.value.chunk_id == "chk_1"
    assert repo.graphs_set == []


def test_defaults_stay_editable_on_a_ready_chunk_that_has_already_moved() -> None:
    """The unmoved requirement is the graph pin's alone — a default names no node."""
    repo = _FakeChunkRepo(facts=_detached_after_running_facts())
    service = _service(repo)

    service.set_defaults(_CHUNK, default_model=["blizzard:basic"], default_effort="medium", by=person())

    assert repo.defaults_set == [("chk_1", ["blizzard:basic"], "medium", [])]


def test_set_graph_reports_chunk_not_editable_before_checking_a_retired_target() -> None:
    """The chunk's own editability is the more fundamental refusal — checked first, so
    it is what a caller sees even when the target graph is *also* retired."""
    repo = _FakeChunkRepo(facts=_running_facts())
    service = _service(repo, graphs=_FakeGraphRepo(retired=frozenset({"gr_2"})))

    with pytest.raises(ChunkNotEditable):
        service.set_graph(_CHUNK, graph=_TARGET_GRAPH, by=person())

    assert repo.graphs_set == []


# --- edit() — intended_migration's window: any non-terminal status. ---

_MIGRATION_TO_GR2 = IntendedMigration(mode=MigrationMode.AUTO, graph_id="gr_2", node_name=None)


@pytest.mark.parametrize(
    "facts_factory",
    [
        _not_ready_facts,
        _ready_facts,
        _running_facts,
        _waiting_on_human_facts,
        _needs_human_facts,
        _paused_facts,
        _delivering_facts,
    ],
    ids=["not_ready", "ready", "running", "waiting_on_human", "needs_human", "paused", "delivering"],
)
def test_edit_intended_migration_writes_on_every_non_terminal_status(facts_factory: Callable[[], ChunkFacts]) -> None:
    repo = _FakeChunkRepo(facts=facts_factory())
    service = _service(repo)

    service.edit(_CHUNK, ChunkEdit(intended_migration=_MIGRATION_TO_GR2), migration_target=_TARGET_GRAPH, by=person())

    assert repo.intended_migrations_set == [("chk_1", _MIGRATION_TO_GR2)]


@pytest.mark.parametrize("facts_factory", [_stopped_facts, _done_facts], ids=["stopped", "done"])
def test_edit_intended_migration_refuses_a_terminal_status(facts_factory: Callable[[], ChunkFacts]) -> None:
    repo = _FakeChunkRepo(facts=facts_factory())
    service = _service(repo)

    with pytest.raises(ChunkNotEditable) as excinfo:
        service.edit(
            _CHUNK, ChunkEdit(intended_migration=_MIGRATION_TO_GR2), migration_target=_TARGET_GRAPH, by=person()
        )

    assert excinfo.value.field == "intended_migration"
    assert repo.intended_migrations_set == []


# --- edit() — urgency's window: any non-terminal status; it writes the column alone. ---


_STANDARD = urgency("standard")
_URGENT = urgency("urgent")
_CARRYING_STANDARD = Chunk(
    chunk_id="chk_1", graph_id="gr_1", work_refs=[], minted_at=_T0, urgency_id=_STANDARD.urgency_id
)


def _urgency_service(facts: ChunkFacts, *held: Urgency) -> tuple[EditService, _FakeChunkRepo]:
    repo = _FakeChunkRepo(facts=facts, current=_CARRYING_STANDARD)
    return _service(repo, urgencies=_FakeUrgencyRepo({u.urgency_id: u for u in held})), repo


@pytest.mark.parametrize(
    "facts_factory",
    [
        _not_ready_facts,
        _ready_facts,
        _running_facts,
        _waiting_on_human_facts,
        _needs_human_facts,
        _paused_facts,
        _delivering_facts,
    ],
    ids=["not_ready", "ready", "running", "waiting_on_human", "needs_human", "paused", "delivering"],
)
def test_edit_urgency_writes_on_every_non_terminal_status(facts_factory: Callable[[], ChunkFacts]) -> None:
    service, repo = _urgency_service(facts_factory(), _URGENT)

    plan = service.edit(_CARRYING_STANDARD, ChunkEdit(urgency=_URGENT), by=person())

    assert repo.urgencies_set == [("chk_1", _URGENT.urgency_id)]
    assert plan.urgency_id == _URGENT.urgency_id
    assert repo.keys_locked == [[urgency_lock(_URGENT.urgency_id)]]


@pytest.mark.parametrize("facts_factory", [_stopped_facts, _done_facts], ids=["stopped", "done"])
def test_edit_urgency_refuses_a_terminal_status(facts_factory: Callable[[], ChunkFacts]) -> None:
    service, repo = _urgency_service(facts_factory(), _URGENT)

    with pytest.raises(ChunkNotEditable) as excinfo:
        service.edit(_CARRYING_STANDARD, ChunkEdit(urgency=_URGENT), by=person())

    assert excinfo.value.field == "urgency"
    assert repo.urgencies_set == []


def test_edit_urgency_the_chunk_already_carries_writes_nothing() -> None:
    service, repo = _urgency_service(_ready_facts(), _STANDARD)

    plan = service.edit(_CARRYING_STANDARD, ChunkEdit(urgency=_STANDARD), by=person())

    assert repo.urgencies_set == []
    assert plan.urgency_id is None


def test_edit_urgency_retired_under_the_lock_is_refused_and_writes_nothing() -> None:
    service, repo = _urgency_service(_ready_facts(), urgency("urgent", retired=True))

    with pytest.raises(UrgencyRetired):
        service.edit(_CARRYING_STANDARD, ChunkEdit(urgency=_URGENT), by=person())

    assert repo.urgencies_set == []


def test_edit_urgency_gone_under_the_lock_is_refused_unknown() -> None:
    service, repo = _urgency_service(_ready_facts())

    with pytest.raises(UrgencyUnknown):
        service.edit(_CARRYING_STANDARD, ChunkEdit(urgency=_URGENT), by=person())

    assert repo.urgencies_set == []


def test_edit_without_an_urgency_locks_no_urgency_key() -> None:
    service, repo = _urgency_service(_ready_facts())

    service.edit(_CARRYING_STANDARD, ChunkEdit(default_effort="high"), by=person())

    assert repo.keys_locked == [[]]
    assert repo.urgencies_set == []


def test_edit_intended_migration_clear_via_null_is_distinct_from_absent() -> None:
    """``None`` clears the intent; leaving the field off ``ChunkEdit`` entirely
    (``UNSET``, the default) leaves it untouched — the two must not collapse."""
    standing = IntendedMigration(mode=MigrationMode.AUTO, graph_id="gr_2", node_name=None)
    repo = _FakeChunkRepo(facts=_running_facts(), current=replace(_CHUNK, intended_migration=standing))
    service = _service(repo)

    service.edit(_CHUNK, ChunkEdit(intended_migration=None), by=person())

    assert repo.intended_migrations_set == [("chk_1", None)]


@pytest.mark.parametrize(
    "edit",
    [
        ChunkEdit(),
        ChunkEdit(intended_migration=None),
        ChunkEdit(default_model=[], default_effort=None, default_harnesses=[]),
        ChunkEdit(environments_wanted=1),
    ],
    ids=["empty", "migration", "defaults", "environments"],
)
def test_an_edit_naming_what_already_stands_writes_nothing(edit: ChunkEdit) -> None:
    repo = _FakeChunkRepo(facts=_ready_facts())
    acts = RecordedActs()

    _service(repo, acts=acts).edit(_CHUNK, edit, by=person())

    assert (repo.defaults_set, repo.intended_migrations_set, acts.acts) == ([], [], [])


def test_edit_with_no_intended_migration_field_at_all_leaves_it_untouched() -> None:
    repo = _FakeChunkRepo(facts=_ready_facts())
    service = _service(repo)

    service.edit(_CHUNK, ChunkEdit(default_model=["blizzard:basic"]), by=person())

    assert repo.intended_migrations_set == []
    # `default_effort` was not supplied, so the write carries its current value.
    assert repo.defaults_set == [("chk_1", ["blizzard:basic"], None, [])]
    # graph_id was never supplied — confirms UNSET, not just "no migration field".
    assert ChunkEdit().graph_id is UNSET


# --- edit() — the semantic refusals for a non-None intended migration. ---


def test_edit_intended_migration_refuses_a_retired_target() -> None:
    repo = _FakeChunkRepo(facts=_running_facts())
    service = _service(repo, graphs=_FakeGraphRepo(retired=frozenset({"gr_2"})))

    with pytest.raises(TargetGraphRetired) as excinfo:
        service.edit(
            _CHUNK, ChunkEdit(intended_migration=_MIGRATION_TO_GR2), migration_target=_TARGET_GRAPH, by=person()
        )

    assert excinfo.value.graph_id == "gr_2"
    assert repo.intended_migrations_set == []


def test_edit_intended_migration_refuses_a_target_equal_to_the_current_pin() -> None:
    repo = _FakeChunkRepo(facts=_running_facts())
    service = _service(repo)
    current_pin_graph = make_graph(_CHUNK.graph_id, "current", created_at=_T0)
    intent = IntendedMigration(mode=MigrationMode.AUTO, graph_id=_CHUNK.graph_id, node_name=None)

    with pytest.raises(MigrationTargetIsCurrentPin) as excinfo:
        service.edit(_CHUNK, ChunkEdit(intended_migration=intent), migration_target=current_pin_graph, by=person())

    assert excinfo.value.graph_id == _CHUNK.graph_id
    assert repo.intended_migrations_set == []


def test_edit_intended_migration_pin_check_uses_the_locked_reads_graph_id_not_the_callers_stale_one() -> None:
    """A concurrent edit that already re-pinned ``graph_id`` between the caller's own
    load and this edit's lock must have the "target equals current pin" check answered
    against the pin it landed, not the one the caller's stale ``chunk`` still carries."""
    stale_chunk = Chunk(chunk_id="chk_1", graph_id="gr_1", work_refs=[], minted_at=_T0)
    fresh_record = Chunk(chunk_id="chk_1", graph_id="gr_2", work_refs=[], minted_at=_T0)
    repo = _FakeChunkRepo(facts=_running_facts(), current=fresh_record)
    service = _service(repo)
    intent = IntendedMigration(mode=MigrationMode.AUTO, graph_id="gr_2", node_name=None)

    with pytest.raises(MigrationTargetIsCurrentPin) as excinfo:
        service.edit(stale_chunk, ChunkEdit(intended_migration=intent), migration_target=_TARGET_GRAPH, by=person())

    assert excinfo.value.graph_id == "gr_2"
    assert repo.intended_migrations_set == []


def test_edit_intended_migration_forced_refuses_a_node_absent_from_the_target() -> None:
    repo = _FakeChunkRepo(facts=_running_facts())
    service = _service(repo)
    intent = IntendedMigration(mode=MigrationMode.FORCED, graph_id="gr_2", node_name="nope")

    with pytest.raises(ForcedNodeUnknown) as excinfo:
        service.edit(
            _CHUNK, ChunkEdit(intended_migration=intent), migration_target=_TARGET_GRAPH_WITH_BUILD, by=person()
        )

    assert excinfo.value.node_name == "nope"
    assert excinfo.value.graph_id == "gr_2"
    assert repo.intended_migrations_set == []


def test_edit_intended_migration_forced_writes_when_the_node_exists_on_the_target() -> None:
    repo = _FakeChunkRepo(facts=_running_facts())
    service = _service(repo)
    intent = IntendedMigration(mode=MigrationMode.FORCED, graph_id="gr_2", node_name="build")

    service.edit(_CHUNK, ChunkEdit(intended_migration=intent), migration_target=_TARGET_GRAPH_WITH_BUILD, by=person())

    assert repo.intended_migrations_set == [("chk_1", intent)]


def test_edit_intended_migration_auto_does_not_check_node_names() -> None:
    """``auto`` carries no ``node_name`` — the forced-only node lookup never fires."""
    repo = _FakeChunkRepo(facts=_running_facts())
    service = _service(repo)

    service.edit(_CHUNK, ChunkEdit(intended_migration=_MIGRATION_TO_GR2), migration_target=_TARGET_GRAPH, by=person())

    assert repo.intended_migrations_set == [("chk_1", _MIGRATION_TO_GR2)]


def test_edit_graph_id_retirement_check_is_not_bypassed_by_a_different_migration_target() -> None:
    """A retired ``graph_id`` target must not slip past its :class:`TargetGraphRetired`
    check just because the request's ``intended_migration`` names a different,
    non-retired graph."""
    repo = _FakeChunkRepo(facts=_ready_facts())
    migration_graph = make_graph("gr_3", "other", entry_node_id="nd_1", created_at=_T0)
    service = _service(repo, graphs=_FakeGraphRepo(retired=frozenset({"gr_2"})))
    intent = IntendedMigration(mode=MigrationMode.AUTO, graph_id="gr_3", node_name=None)

    with pytest.raises(TargetGraphRetired) as excinfo:
        service.edit(
            _CHUNK,
            ChunkEdit(graph_id="gr_2", intended_migration=intent),
            graph_target=_TARGET_GRAPH,
            migration_target=migration_graph,
            by=person(),
        )

    assert excinfo.value.graph_id == "gr_2"
    assert repo.graphs_set == []
    assert repo.intended_migrations_set == []


# --- edit() — mixed and all-editable bodies, all-or-nothing. ---


def test_edit_applies_every_supplied_field_in_one_edit() -> None:
    repo = _FakeChunkRepo(facts=_ready_facts())
    service = _service(repo)

    service.edit(
        _CHUNK,
        ChunkEdit(graph_id="gr_2", default_model=["blizzard:basic"], default_effort="high"),
        graph_target=_TARGET_GRAPH,
        by=person(),
    )

    assert repo.graphs_set == [("chk_1", "gr_2")]
    assert repo.defaults_set == [("chk_1", ["blizzard:basic"], "high", [])]


def test_edit_naming_only_default_harnesses_leaves_the_other_two_defaults_at_their_current_values() -> None:
    chunk = Chunk(
        chunk_id="chk_1",
        graph_id="gr_1",
        work_refs=[],
        minted_at=_T0,
        default_model=["blizzard:basic"],
        default_effort="medium",
    )
    repo = _FakeChunkRepo(facts=_ready_facts(), current=chunk)
    service = _service(repo)

    service.edit(chunk, ChunkEdit(default_harnesses=["claude_code"]), by=person())

    assert repo.defaults_set == [("chk_1", ["blizzard:basic"], "medium", ["claude_code"])]


def test_edit_naming_only_default_harnesses_carries_the_locked_reads_values_not_the_callers_stale_ones() -> None:
    """A concurrent edit that already changed ``default_model``/``default_effort``
    between the caller's own load and this edit's lock must not have that change
    silently reverted by this trio write carrying the caller's stale snapshot instead
    of the handle's own re-read."""
    stale_chunk = Chunk(
        chunk_id="chk_1", graph_id="gr_1", work_refs=[], minted_at=_T0, default_model=["blizzard:basic"]
    )
    fresh_record = Chunk(
        chunk_id="chk_1",
        graph_id="gr_1",
        work_refs=[],
        minted_at=_T0,
        default_model=["blizzard:opus"],
        default_effort="high",
    )
    repo = _FakeChunkRepo(facts=_ready_facts(), current=fresh_record)
    service = _service(repo)

    service.edit(stale_chunk, ChunkEdit(default_harnesses=["claude_code"]), by=person())

    assert repo.defaults_set == [("chk_1", ["blizzard:opus"], "high", ["claude_code"])]


def test_edit_refuses_default_harnesses_once_claimed() -> None:
    repo = _FakeChunkRepo(facts=_running_facts())
    service = _service(repo)

    with pytest.raises(ChunkNotEditable) as excinfo:
        service.edit(_CHUNK, ChunkEdit(default_harnesses=["claude_code"]), by=person())

    assert excinfo.value.field == "default_harnesses"
    assert repo.defaults_set == []


def test_edit_refuses_a_mixed_body_on_one_field_and_writes_nothing() -> None:
    """``default_model`` is editable only pre-claim; a running chunk's
    ``intended_migration`` is editable, but the whole body is refused (and nothing
    written) because ``default_model`` isn't — named on the exception."""
    repo = _FakeChunkRepo(facts=_running_facts())
    service = _service(repo)

    with pytest.raises(ChunkNotEditable) as excinfo:
        service.edit(
            _CHUNK,
            ChunkEdit(default_model=["blizzard:basic"], intended_migration=_MIGRATION_TO_GR2),
            migration_target=_TARGET_GRAPH,
            by=person(),
        )

    assert excinfo.value.field == "default_model"
    assert repo.defaults_set == []
    assert repo.intended_migrations_set == []


def test_edit_with_an_empty_chunk_edit_writes_nothing() -> None:
    repo = _FakeChunkRepo(facts=_running_facts())
    service = _service(repo)

    service.edit(_CHUNK, ChunkEdit(), by=person())

    assert repo.graphs_set == []
    assert repo.defaults_set == []
    assert repo.intended_migrations_set == []


def test_edit_raises_chunk_not_found_for_a_chunk_gone_under_the_lock() -> None:
    """A `None` load off the locked handle means gone under this lock — refuse rather
    than substitute a synthetic status, mirroring `DeleteService.delete`."""
    repo = _FakeChunkRepo(facts=None)
    service = _service(repo)

    with pytest.raises(ChunkNotFound):
        service.edit(_CHUNK, ChunkEdit(default_effort="high"), by=person())

    assert repo.defaults_set == []


@pytest.mark.parametrize(
    ("facts_factory", "editable"),
    [
        (_not_ready_facts, True),
        (_ready_facts, True),
        (_detached_after_running_facts, False),
        (_running_facts, False),
        (_done_facts, False),
    ],
    ids=["not-ready", "ready", "ready-but-moved", "claimed", "done"],
)
def test_is_graph_editable_matches_the_graph_edit_admission(
    facts_factory: Callable[[], ChunkFacts], editable: bool
) -> None:
    assert is_graph_editable(facts_factory()) is editable


@pytest.mark.parametrize("value", [0, -1, True, None, 1.5, 2147483648])
def test_environments_wanted_rejects_invalid_values(value: Any) -> None:
    from winter_fleet.hub.domain.operations.edit import plan_edit

    with pytest.raises(ValueError, match="positive integer"):
        plan_edit(_CHUNK, ChunkFacts(minted=True), ChunkEdit(environments_wanted=value))


def test_environments_wanted_edit_window() -> None:
    from winter_fleet.hub.domain.operations.edit import plan_edit

    assert plan_edit(_CHUNK, ChunkFacts(minted=True), ChunkEdit(environments_wanted=3)).environments_wanted == 3
    assert (
        plan_edit(_CHUNK, ChunkFacts(minted=True), ChunkEdit(environments_wanted=2147483647)).environments_wanted
        == 2147483647
    )
    assert (
        plan_edit(_CHUNK, ChunkFacts(minted=True, promoted=True), ChunkEdit(environments_wanted=2)).environments_wanted
        == 2
    )
    with pytest.raises(ChunkNotEditable):
        plan_edit(_CHUNK, ChunkFacts(minted=True, stopped=True), ChunkEdit(environments_wanted=2))
