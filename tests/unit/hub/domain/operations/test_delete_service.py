"""DeleteService (unit tier) — the operator's deletion of an unacquired chunk,
withdrawing its hub items.

A fake stands in for each repository — only the methods :class:`DeleteService` actually
calls are meaningfully implemented; every other seam raises loudly if called. Mirrors
``CompleteService``'s own fake shape (``tests/unit/hub/domain/operations/test_complete_service.py``)."""

from __future__ import annotations

from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, cast

import pytest

from tests.support.acts import RecordedActs, person
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.node_steps import Executor
from winter_fleet.foundation.work_items import WorkItemClosure
from winter_fleet.hub.domain.chunk.errors import ChunkNotFound
from winter_fleet.hub.domain.chunk.model import (
    Chunk,
    ChunkFacts,
    DependencyEdge,
    EscalationFact,
    PauseFact,
    QuestionFact,
    RouteCreatedFact,
    TransitionFact,
    WorkRef,
    work_item_lock,
)
from winter_fleet.hub.domain.chunk.ports.dependencies import DEPENDENCIES_LOCK, IWriteChunkDependenciesRepository
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.record import IWriteChunkRecordRepository
from winter_fleet.hub.domain.graph.model import RESERVED_TERMINAL
from winter_fleet.hub.domain.kernel.locks import HubLock, LockKey
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions, LockedTransaction, Transaction
from winter_fleet.hub.domain.operations.delete import ChunkHasDependents, ChunkNotDeletable, DeleteService

_T0 = datetime(2026, 1, 1, tzinfo=UTC)
_CHUNK = Chunk(chunk_id="chk_1", graph_id="gr_1", work_refs=[], minted_at=_T0)


@dataclass
class _FakeItemsRepo:
    """Records the hub-item withdrawals deletion performs; any other call is a failure."""

    deleted: list[tuple[str, str, datetime]] = field(default_factory=list[tuple[str, str, datetime]])
    work_refs_seen: list[list[WorkRef]] = field(default_factory=list[list[WorkRef]])
    withdrawals: list[tuple[WorkRef, datetime, Transaction | None]] = field(
        default_factory=list[tuple[WorkRef, datetime, Transaction | None]]
    )
    closed: dict[WorkRef, WorkItemClosure] = field(default_factory=dict[WorkRef, WorkItemClosure])
    keys: list[LockKey] = field(default_factory=list[LockKey])

    def closures(
        self, pointers: Sequence[WorkRef], *, transaction: Transaction | None = None
    ) -> Mapping[WorkRef, WorkItemClosure | None]:
        return {p: self.closed.get(p) for p in pointers}

    def withdraw_open(self, pointer: WorkRef, *, at: datetime, transaction: LockedTransaction) -> None:
        assert work_item_lock(pointer) in self.keys, "withdrawn under a token not covering the item's key"
        self.work_refs_seen.append([pointer])
        self.withdrawals.append((pointer, at, transaction))

    def __getattr__(self, name: str) -> Any:
        raise NotImplementedError(f"DeleteService should not touch items.{name!r}")


@dataclass
class _FakeExclusiveWrites:
    """One fake standing behind the facts, record, dependencies, and transaction ports
    ``DeleteService`` consumes, over a fixed set of facts and edges."""

    chunk_facts: ChunkFacts | None
    edges: list[DependencyEdge]
    current: Chunk | None = None

    items: _FakeItemsRepo = field(default_factory=_FakeItemsRepo)
    releases: list[tuple[str, str, datetime, LockedTransaction]] = field(
        default_factory=list[tuple[str, str, datetime, LockedTransaction]]
    )
    delete_transactions: list[LockedTransaction] = field(default_factory=list[LockedTransaction])
    # Successive re-reads, one per run; once exhausted the last stands.
    rereads: list[Chunk] = field(default_factory=list[Chunk])
    declared: list[tuple[list[str], list[LockKey]]] = field(default_factory=list[tuple[list[str], list[LockKey]]])

    @contextmanager
    def begin(self) -> Generator[Transaction]:
        yield cast(Transaction, self)

    def lock_set(
        self, *, chunks: Sequence[str] = (), keys: Sequence[LockKey] = (), hub: Sequence[HubLock] = ()
    ) -> LockedTransaction:
        self.declared.append((list(chunks), list(keys)))
        self.items.keys = list(keys)
        return cast(LockedTransaction, self)

    def load_facts(self, chunk_id: str, *, transaction: Transaction | None = None) -> ChunkFacts | None:
        return self.chunk_facts

    def standing_edges_for(self, chunk_id: str, *, transaction: Transaction | None = None) -> list[DependencyEdge]:
        return self.edges

    def get(self, chunk_id: str, *, transaction: Transaction | None = None) -> Chunk | None:
        if self.rereads:
            self.current = self.rereads.pop(0)
        return self.current

    def record_deleted(self, chunk_id: str, *, by: str, at: datetime, transaction: LockedTransaction) -> int:
        self.items.deleted.append((chunk_id, by, at))
        self.delete_transactions.append(transaction)
        return 1

    def release_outgoing(self, chunk_id: str, *, by: str, at: datetime, transaction: LockedTransaction) -> None:
        self.releases.append((chunk_id, by, at, transaction))


def _service(
    facts: ChunkFacts | None,
    *,
    clock: FixedClock | None = None,
    standing_edges: list[DependencyEdge] | None = None,
    current: Chunk | None = None,
) -> tuple[DeleteService, _FakeItemsRepo]:
    items = _FakeItemsRepo()
    repo = _FakeExclusiveWrites(facts, standing_edges or [], current, items)
    service = DeleteService(
        items=items,
        clock=clock or FixedClock(instant=_T0),
        facts=cast(IReadChunkFactsRepository, repo),
        record=cast(IWriteChunkRecordRepository, repo),
        dependencies=cast(IWriteChunkDependenciesRepository, repo),
        transactions=cast(IHubTransactions, repo),
        acts=RecordedActs(),
    )
    return service, items


def _not_ready_facts() -> ChunkFacts:
    return ChunkFacts(minted=True)


def _ready_facts() -> ChunkFacts:
    return ChunkFacts(minted=True, promoted=True)


def _running_facts() -> ChunkFacts:
    return ChunkFacts(minted=True, promoted=True, routes_created=[RouteCreatedFact(created_at=_T0)])


def _stopped_facts() -> ChunkFacts:
    return ChunkFacts(minted=True, stopped=True, stopped_at=_T0)


def _paused_facts() -> ChunkFacts:
    return ChunkFacts(minted=True, promoted=True, pauses=[PauseFact(paused=True, set_at=_T0, set_by="operator")])


def _waiting_on_human_facts() -> ChunkFacts:
    return ChunkFacts(
        minted=True, promoted=True, questions=[QuestionFact(question_id="qn_1", asked_at=_T0, answered=False)]
    )


def _needs_human_facts() -> ChunkFacts:
    return ChunkFacts(
        minted=True,
        promoted=True,
        escalations=[EscalationFact(epoch=1, recorded_at=_T0, takeover_command="", wrapped_takeover_command="")],
    )


def _delivering_facts() -> ChunkFacts:
    return ChunkFacts(
        minted=True,
        promoted=True,
        transitions=[TransitionFact(to_node_id="nd_hub", to_node_executor=Executor.HUB, epoch=1, recorded_at=_T0)],
    )


def _done_via_transition_facts() -> ChunkFacts:
    return ChunkFacts(
        minted=True,
        transitions=[
            TransitionFact(to_node_id=RESERVED_TERMINAL, to_node_executor=Executor.HUB, epoch=1, recorded_at=_T0)
        ],
    )


def _done_via_operator_completion_facts() -> ChunkFacts:
    return ChunkFacts(minted=True, operator_completed=True, operator_completed_at=_T0)


@pytest.mark.parametrize("facts_factory", [_not_ready_facts, _ready_facts], ids=["not_ready", "ready"])
def test_delete_succeeds_at_every_groupable_status(facts_factory: Callable[[], ChunkFacts]) -> None:
    service, items = _service(facts_factory())

    fact_id = service.delete(_CHUNK, by=person("operator"))

    assert fact_id == 1
    assert items.deleted == [("chk_1", "operator", _T0)]


@pytest.mark.parametrize(
    "facts_factory",
    [
        _running_facts,
        _stopped_facts,
        _paused_facts,
        _waiting_on_human_facts,
        _needs_human_facts,
        _delivering_facts,
        _done_via_transition_facts,
        _done_via_operator_completion_facts,
    ],
    ids=[
        "running",
        "stopped",
        "paused",
        "waiting_on_human",
        "needs_human",
        "delivering",
        "done_via_transition",
        "done_via_operator_completion",
    ],
)
def test_delete_refuses_a_non_groupable_status(facts_factory: Callable[[], ChunkFacts]) -> None:
    """Deletion is refused at every status outside ``PRE_CLAIM_STATUSES`` — ``paused``
    refused right alongside the runner-held and terminal statuses, not a special case."""
    service, items = _service(facts_factory())

    with pytest.raises(ChunkNotDeletable):
        service.delete(_CHUNK, by=person("operator"))

    assert items.deleted == []


def test_delete_names_the_chunk_and_status_in_its_refusal_message() -> None:
    service, _ = _service(_running_facts())

    with pytest.raises(ChunkNotDeletable) as excinfo:
        service.delete(_CHUNK, by=person("operator"))

    assert "chk_1" in str(excinfo.value)
    assert "running" in str(excinfo.value)
    assert "deletion" in str(excinfo.value)  # names deletion, not grouping


def test_delete_raises_chunk_not_found_for_an_already_gone_chunk() -> None:
    """Idempotent-by-guard: a chunk already grouped or deleted away resolves to
    ``None`` from both ``get``/``load_facts`` — the guard raises before any write."""
    service, items = _service(None)

    with pytest.raises(ChunkNotFound):
        service.delete(_CHUNK, by=person("operator"))

    assert items.deleted == []


def test_delete_uses_the_injected_clock_not_the_wall_clock() -> None:
    later = datetime(2026, 6, 1, tzinfo=UTC)
    service, items = _service(_not_ready_facts(), clock=FixedClock(instant=later))

    service.delete(_CHUNK, by=person("operator"))

    assert items.deleted == [("chk_1", "operator", later)]


def _edge(dependent_chunk_id: str, prerequisite_chunk_id: str) -> DependencyEdge:
    return DependencyEdge(
        dependency_id=f"dep_{dependent_chunk_id}_{prerequisite_chunk_id}",
        dependent_chunk_id=dependent_chunk_id,
        prerequisite_chunk_id=prerequisite_chunk_id,
        declared_at=_T0,
        declared_by="operator",
    )


def test_delete_refuses_a_chunk_that_is_a_standing_prerequisite() -> None:
    """A chunk named as another's prerequisite by a standing edge cannot be deleted
    — refused rather than orphaning the dependent's marking."""
    edges = [_edge("chk_dependent", "chk_1")]
    service, items = _service(_not_ready_facts(), standing_edges=edges)

    with pytest.raises(ChunkHasDependents) as excinfo:
        service.delete(_CHUNK, by=person("operator"))

    assert "chk_1" in str(excinfo.value)
    assert "chk_dependent" in str(excinfo.value)
    assert items.deleted == []


def test_delete_names_every_dependent_in_its_refusal() -> None:
    edges = [_edge("chk_dependent_a", "chk_1"), _edge("chk_dependent_b", "chk_1")]
    service, items = _service(_not_ready_facts(), standing_edges=edges)

    with pytest.raises(ChunkHasDependents) as excinfo:
        service.delete(_CHUNK, by=person("operator"))

    assert excinfo.value.dependent_chunk_ids == ["chk_dependent_a", "chk_dependent_b"]
    assert "chk_dependent_a" in str(excinfo.value)
    assert "chk_dependent_b" in str(excinfo.value)
    assert items.deleted == []


def test_delete_succeeds_for_a_chunk_that_is_itself_a_dependent() -> None:
    """``chk_1`` holds its own outgoing edge (it is the dependent, not the
    prerequisite) — deletion is not refused on an outgoing edge; the release of that
    edge is proven at component tier, against the real store."""
    edges = [_edge("chk_1", "chk_prerequisite")]
    service, items = _service(_not_ready_facts(), standing_edges=edges)

    fact_id = service.delete(_CHUNK, by=person("operator"))

    assert fact_id == 1
    assert items.deleted == [("chk_1", "operator", _T0)]


def test_delete_withdraws_the_locked_reads_work_refs_not_the_callers_stale_ones() -> None:
    """A fold that landed a fresh work ref onto this chunk between the caller's own load
    and this delete's lock must have that ref withdrawn too, not silently kept alive
    because the write below still carried the caller's stale, pre-fold ``work_refs``."""
    stale_chunk = Chunk(chunk_id="chk_1", graph_id="gr_1", work_refs=[], minted_at=_T0)
    fresh_ref = WorkRef(source="hub", ref="folded-in")
    fresh_record = Chunk(chunk_id="chk_1", graph_id="gr_1", work_refs=[fresh_ref], minted_at=_T0)
    service, items = _service(_not_ready_facts(), current=fresh_record)

    service.delete(stale_chunk, by=person("operator"))

    assert items.work_refs_seen == [[fresh_ref]]


def test_delete_shares_one_locked_transaction_and_timestamp_for_all_writes() -> None:
    at = datetime(2026, 7, 1, tzinfo=UTC)
    first = WorkRef(source="hub", ref="1")
    second = WorkRef(source="hub", ref="2")
    forge = WorkRef(source="forge", ref="3")
    current = Chunk(chunk_id="chk_1", graph_id="gr_1", work_refs=[first, forge, second], minted_at=_T0)
    items = _FakeItemsRepo()
    repo = _FakeExclusiveWrites(_not_ready_facts(), [], current, items)
    service = DeleteService(
        items=items,
        clock=FixedClock(instant=at),
        facts=cast(IReadChunkFactsRepository, repo),
        record=cast(IWriteChunkRecordRepository, repo),
        dependencies=cast(IWriteChunkDependenciesRepository, repo),
        transactions=cast(IHubTransactions, repo),
        acts=RecordedActs(),
    )

    service.delete(_CHUNK, by=person("alice"))

    assert items.deleted == [("chk_1", "alice", at)]
    assert repo.delete_transactions == [repo]
    assert repo.releases == [("chk_1", "alice", at, repo)]
    assert items.withdrawals == [(first, at, repo), (second, at, repo)]


def test_delete_reruns_over_a_hub_ref_outside_its_declared_keys_writing_nothing_first() -> None:
    """A hub ref folded in after the pre-read lies outside the run's declared keys: that run
    writes nothing and returns, and the delete runs again declaring the union, then withdraws it."""
    known = WorkRef(source="hub", ref="1")
    folded = WorkRef(source="hub", ref="folded-in")
    caller_chunk = Chunk(chunk_id="chk_1", graph_id="gr_1", work_refs=[known], minted_at=_T0)
    reread = Chunk(chunk_id="chk_1", graph_id="gr_1", work_refs=[known, folded], minted_at=_T0)
    items = _FakeItemsRepo()
    repo = _FakeExclusiveWrites(_not_ready_facts(), [], rereads=[reread], items=items)
    writes_after_first_run: list[int] = []
    original_get = repo.get

    def counting_get(chunk_id: str, *, transaction: Transaction | None = None) -> Chunk | None:
        if len(repo.declared) == 2:
            writes_after_first_run.append(len(items.deleted) + len(repo.releases) + len(items.withdrawals))
        return original_get(chunk_id, transaction=transaction)

    repo.get = counting_get  # observe the re-read on the fake
    service = DeleteService(
        items=items,
        clock=FixedClock(instant=_T0),
        facts=cast(IReadChunkFactsRepository, repo),
        record=cast(IWriteChunkRecordRepository, repo),
        dependencies=cast(IWriteChunkDependenciesRepository, repo),
        transactions=cast(IHubTransactions, repo),
        acts=RecordedActs(),
    )

    service.delete(caller_chunk, by=person("operator"))

    assert repo.declared == [
        (["chk_1"], [DEPENDENCIES_LOCK, work_item_lock(known)]),
        (["chk_1"], sorted([DEPENDENCIES_LOCK, work_item_lock(known), work_item_lock(folded)])),
    ]
    assert writes_after_first_run == [0]
    assert items.deleted == [("chk_1", "operator", _T0)]
    assert [w[0] for w in items.withdrawals] == [known, folded]


def test_delete_leaves_a_closed_hub_item_unwritten() -> None:
    open_ref = WorkRef(source="hub", ref="1")
    delivered = WorkRef(source="hub", ref="2")
    current = Chunk(chunk_id="chk_1", graph_id="gr_1", work_refs=[open_ref, delivered], minted_at=_T0)
    service, items = _service(_not_ready_facts(), current=current)
    items.closed[delivered] = WorkItemClosure.DELIVERED

    service.delete(current, by=person("operator"))

    assert [w[0] for w in items.withdrawals] == [open_ref]


def test_delete_declares_the_chunk_and_every_hub_refs_key_once() -> None:
    hub_ref = WorkRef(source="hub", ref="1")
    forge = WorkRef(source="forge", ref="3")
    current = Chunk(chunk_id="chk_1", graph_id="gr_1", work_refs=[hub_ref, forge], minted_at=_T0)
    items = _FakeItemsRepo()
    repo = _FakeExclusiveWrites(_not_ready_facts(), [], current, items)
    service = DeleteService(
        items=items,
        clock=FixedClock(instant=_T0),
        facts=cast(IReadChunkFactsRepository, repo),
        record=cast(IWriteChunkRecordRepository, repo),
        dependencies=cast(IWriteChunkDependenciesRepository, repo),
        transactions=cast(IHubTransactions, repo),
        acts=RecordedActs(),
    )

    service.delete(current, by=person("operator"))

    assert repo.declared == [(["chk_1"], [DEPENDENCIES_LOCK, work_item_lock(hub_ref)])]
