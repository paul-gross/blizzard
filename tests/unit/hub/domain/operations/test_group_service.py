"""GroupService (unit tier) — folding chunks into a survivor, carrying each folded
chunk's dependency edges onto it.

A fake stands in for each repository — only the methods :class:`GroupService` actually
calls are meaningfully implemented; every other seam raises loudly if called. Mirrors
``DeleteService``'s own fake shape (``tests/unit/hub/domain/operations/test_delete_service.py``)."""

from __future__ import annotations

from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest

from tests.support.acts import RecordedActs, person
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.hub.domain.chunk.errors import ChunkNotFound
from winter_fleet.hub.domain.chunk.model import (
    Chunk,
    ChunkFacts,
    ChunkProjectMissing,
    DependencyEdge,
    RouteCreatedFact,
    WorkRef,
)
from winter_fleet.hub.domain.chunk.ports.dependencies import (
    DEPENDENCIES_LOCK,
    FoldMint,
    FoldTarget,
    IWriteChunkDependenciesRepository,
)
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.chunk.ports.work_refs import IWriteChunkWorkRefsRepository
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions, LockedTransaction, Transaction
from winter_fleet.hub.domain.operations.queue import (
    ChunkNotGroupable,
    ChunksInDifferentProjects,
    FoldWouldCloseCycle,
    GroupService,
)
from winter_fleet.hub.domain.projects.model import ProjectId

_T0 = datetime(2026, 1, 1, tzinfo=UTC)
_ALPHA = ProjectId("proj_alpha")
_BETA = ProjectId("proj_beta")


def _chunk(chunk_id: str, *, work_refs: list[WorkRef] | None = None, project_id: ProjectId | None = _ALPHA) -> Chunk:
    return Chunk(chunk_id=chunk_id, graph_id="gr_1", work_refs=work_refs or [], minted_at=_T0, project_id=project_id)


def _edge(
    dependent_chunk_id: str,
    prerequisite_chunk_id: str,
    *,
    dependency_id: str | None = None,
    declared_at: datetime = _T0,
) -> DependencyEdge:
    return DependencyEdge(
        dependency_id=dependency_id or f"dep_{dependent_chunk_id}_{prerequisite_chunk_id}",
        dependent_chunk_id=dependent_chunk_id,
        prerequisite_chunk_id=prerequisite_chunk_id,
        declared_at=declared_at,
        declared_by="operator",
    )


def _not_ready_facts() -> ChunkFacts:
    return ChunkFacts(minted=True)


def _running_facts() -> ChunkFacts:
    return ChunkFacts(minted=True, promoted=True, routes_created=[RouteCreatedFact(created_at=_T0)])


@dataclass
class _FakeWorkRefsRepo:
    """Only ``add_work_refs`` is live — see module docstring."""

    added: list[tuple[str, list[WorkRef]]] = field(default_factory=list[tuple[str, list[WorkRef]]])

    def add_work_refs(
        self, chunk_id: str, pointers: list[WorkRef], *, at: datetime, transaction: LockedTransaction
    ) -> None:
        assert transaction is _TOKEN
        self.added.append((chunk_id, pointers))

    def __getattr__(self, name: str) -> Any:
        raise NotImplementedError(f"GroupService should not touch work_refs.{name!r}")


@dataclass
class _FakeDependenciesRepo:
    """Only ``list_standing_edges``/``record_fold`` are live — see module docstring."""

    edges: list[DependencyEdge] = field(default_factory=list[DependencyEdge])
    folds: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    fold_calls: int = 0
    _next_id: int = 1

    def list_standing_edges(self, *, transaction: Any = None) -> list[DependencyEdge]:
        assert transaction is _TOKEN
        return self.edges

    def record_fold(
        self,
        targets: list[FoldTarget],
        *,
        grouped_into: str,
        by: str,
        at: datetime,
        transaction: Any,
    ) -> dict[str, int]:
        assert transaction is _TOKEN
        self.fold_calls += 1
        grouped_ids: dict[str, int] = {}
        for target in targets:
            self.folds.append(
                {
                    "chunk_id": target.chunk_id,
                    "grouped_into": grouped_into,
                    "release": target.release,
                    "mint": target.mint,
                    "by": by,
                    "at": at,
                }
            )
            grouped_ids[target.chunk_id] = self._next_id
            self._next_id += 1
        return grouped_ids

    def __getattr__(self, name: str) -> Any:
        raise NotImplementedError(f"GroupService should not touch dependencies.{name!r}")


@dataclass
class _FakeRecordRepo:
    """Only ``get`` is live — see module docstring."""

    chunks: dict[str, Chunk]

    def get(self, chunk_id: str, *, transaction: Transaction | None = None) -> Chunk | None:
        assert transaction is _TOKEN
        return self.chunks.get(chunk_id)

    def get_many(self, chunk_ids: Sequence[str], *, transaction: Transaction | None = None) -> dict[str, Chunk]:
        assert transaction is _TOKEN
        return {cid: self.chunks[cid] for cid in chunk_ids if cid in self.chunks}

    def __getattr__(self, name: str) -> Any:
        raise NotImplementedError(f"GroupService should not touch record.{name!r}")


@dataclass
class _FakeFactsRepo:
    """Only ``load_facts`` is live — see module docstring."""

    facts: dict[str, ChunkFacts]

    def load_facts_for(
        self, chunk_ids: Sequence[str], *, transaction: Transaction | None = None
    ) -> dict[str, ChunkFacts]:
        assert transaction is _TOKEN
        return {cid: self.facts[cid] for cid in chunk_ids if cid in self.facts}

    def __getattr__(self, name: str) -> Any:
        raise NotImplementedError(f"GroupService should not touch facts.{name!r}")


_TOKEN = cast(LockedTransaction, object())


class _FakeTransactions:
    @contextmanager
    def begin(self) -> Generator[Any]:
        yield self

    def lock_set(self, *, chunks: Sequence[str], keys: Sequence[Any]) -> LockedTransaction:
        assert chunks[0] == "chk_survivor"
        assert keys == [DEPENDENCIES_LOCK]
        return _TOKEN


def _service(
    chunks: dict[str, Chunk],
    facts: dict[str, ChunkFacts],
    *,
    edges: list[DependencyEdge] | None = None,
    clock: FixedClock | None = None,
) -> tuple[GroupService, _FakeWorkRefsRepo, _FakeDependenciesRepo]:
    work_refs = _FakeWorkRefsRepo()
    dependencies = _FakeDependenciesRepo(edges=list(edges or []))
    record_repo = _FakeRecordRepo(chunks=chunks)
    facts_repo = _FakeFactsRepo(facts=facts)
    service = GroupService(
        work_refs=cast(IWriteChunkWorkRefsRepository, work_refs),
        dependencies=cast(IWriteChunkDependenciesRepository, dependencies),
        transactions=cast(IHubTransactions, _FakeTransactions()),
        record=cast(IReadChunkRecordRepository, record_repo),
        facts=cast(IReadChunkFactsRepository, facts_repo),
        clock=clock or FixedClock(instant=_T0),
        acts=RecordedActs(),
    )
    return service, work_refs, dependencies


def test_fold_internal_edge_releases_and_mints_nothing() -> None:
    """The survivor already depends on the folded target — both endpoints collapse to
    the survivor after remap, so the edge is released and nothing is minted."""
    chunks = {"chk_survivor": _chunk("chk_survivor"), "chk_target": _chunk("chk_target")}
    facts = {"chk_survivor": _not_ready_facts(), "chk_target": _not_ready_facts()}
    edges = [_edge("chk_survivor", "chk_target")]
    service, _, dependencies = _service(chunks, facts, edges=edges)

    service.group("chk_survivor", ["chk_target"], by=person())

    assert len(dependencies.folds) == 1
    fold = dependencies.folds[0]
    assert fold["chunk_id"] == "chk_target"
    assert fold["release"] == ["dep_chk_survivor_chk_target"]
    assert fold["mint"] == []


def test_edge_duplicating_a_standing_survivor_edge_releases_and_mints_nothing() -> None:
    """The target's edge to an outside chunk duplicates one already standing directly on
    the survivor — released, but no second edge minted."""
    chunks = {"chk_survivor": _chunk("chk_survivor"), "chk_target": _chunk("chk_target")}
    facts = {"chk_survivor": _not_ready_facts(), "chk_target": _not_ready_facts()}
    edges = [
        _edge("chk_survivor", "chk_outside", dependency_id="dep_survivor_outside"),
        _edge("chk_target", "chk_outside", dependency_id="dep_target_outside"),
    ]
    service, _, dependencies = _service(chunks, facts, edges=edges)

    service.group("chk_survivor", ["chk_target"], by=person())

    assert len(dependencies.folds) == 1
    fold = dependencies.folds[0]
    assert fold["release"] == ["dep_target_outside"]
    assert fold["mint"] == []


def test_two_targets_sharing_an_outside_edge_mint_only_once_across_the_fold() -> None:
    """Two folded targets each depend on the same outside chunk, same direction — only
    the first target's remapped pair mints; the second's collapses as a duplicate."""
    chunks = {
        "chk_survivor": _chunk("chk_survivor"),
        "chk_a": _chunk("chk_a"),
        "chk_b": _chunk("chk_b"),
    }
    facts = {cid: _not_ready_facts() for cid in chunks}
    edges = [
        _edge("chk_a", "chk_outside", dependency_id="dep_a_outside"),
        _edge("chk_b", "chk_outside", dependency_id="dep_b_outside"),
    ]
    service, _, dependencies = _service(chunks, facts, edges=edges)

    service.group("chk_survivor", ["chk_a", "chk_b"], by=person())

    assert len(dependencies.folds) == 2
    by_chunk = {fold["chunk_id"]: fold for fold in dependencies.folds}
    assert by_chunk["chk_a"]["release"] == ["dep_a_outside"]
    assert by_chunk["chk_a"]["mint"] == [FoldMint("chk_survivor", "chk_outside", _T0)]
    assert by_chunk["chk_b"]["release"] == ["dep_b_outside"]
    assert by_chunk["chk_b"]["mint"] == []  # the pair already resulted from chk_a's mint


def test_two_targets_with_an_edge_between_them_reach_the_seam_in_one_fold_call() -> None:
    """``chk_b`` depends on ``chk_a``, both folded into the same survivor:
    every target's split reaches the seam in one ``record_fold`` call, so a real
    store can't let one target's row commit ahead of the other's edge release."""
    chunks = {"chk_survivor": _chunk("chk_survivor"), "chk_a": _chunk("chk_a"), "chk_b": _chunk("chk_b")}
    facts = {cid: _not_ready_facts() for cid in chunks}
    edges = [_edge("chk_b", "chk_a", dependency_id="dep_b_a")]
    service, _, dependencies = _service(chunks, facts, edges=edges)

    service.group("chk_survivor", ["chk_a", "chk_b"], by=person())

    assert dependencies.fold_calls == 1
    by_chunk = {fold["chunk_id"]: fold for fold in dependencies.folds}
    assert by_chunk["chk_b"]["release"] == ["dep_b_a"]
    assert by_chunk["chk_b"]["mint"] == []
    assert by_chunk["chk_a"]["release"] == []
    assert by_chunk["chk_a"]["mint"] == []


def test_a_genuinely_new_edge_is_released_and_re_minted_attributed_to_its_own_target() -> None:
    """An edge naming no other folded or duplicate pair is released and re-minted with
    the remapped pair, attributed to the target chunk that owned the original edge."""
    chunks = {"chk_survivor": _chunk("chk_survivor"), "chk_target": _chunk("chk_target")}
    facts = {cid: _not_ready_facts() for cid in chunks}
    edges = [_edge("chk_dependent", "chk_target", dependency_id="dep_dependent_target")]
    service, _, dependencies = _service(chunks, facts, edges=edges)

    service.group("chk_survivor", ["chk_target"], by=person())

    assert len(dependencies.folds) == 1
    fold = dependencies.folds[0]
    assert fold["chunk_id"] == "chk_target"
    assert fold["release"] == ["dep_dependent_target"]
    assert fold["mint"] == [FoldMint("chk_dependent", "chk_survivor", _T0)]
    assert fold["by"] == "fold"


def test_a_minted_pair_carries_its_source_edges_declared_at() -> None:
    """The fold's own instant stamps only the release; the re-minted edge keeps the
    instant the edge it replaces was first declared."""
    earlier = _T0 - timedelta(hours=3)
    chunks = {"chk_survivor": _chunk("chk_survivor"), "chk_target": _chunk("chk_target")}
    facts = {cid: _not_ready_facts() for cid in chunks}
    edges = [_edge("chk_dependent", "chk_target", dependency_id="dep_old", declared_at=earlier)]
    service, _, dependencies = _service(chunks, facts, edges=edges)

    service.group("chk_survivor", ["chk_target"], by=person())

    fold = dependencies.folds[0]
    assert fold["mint"] == [FoldMint("chk_dependent", "chk_survivor", earlier)]
    assert fold["at"] != earlier


def test_a_later_standing_survivor_edge_is_released_and_re_minted_at_the_earlier_instant() -> None:
    """D->target@t1 and D->survivor@t3 collapse to one pair: the later standing edge is
    released too — attributed to the target owning the earlier edge — and the pair
    re-minted at t1, so the earliest-declared naming survives the fold."""
    t1, t3 = _T0 - timedelta(hours=3), _T0 - timedelta(hours=1)
    chunks = {"chk_survivor": _chunk("chk_survivor"), "chk_target": _chunk("chk_target")}
    facts = {cid: _not_ready_facts() for cid in chunks}
    edges = [
        _edge("chk_dependent", "chk_target", dependency_id="dep_target", declared_at=t1),
        _edge("chk_dependent", "chk_survivor", dependency_id="dep_survivor", declared_at=t3),
    ]
    service, _, dependencies = _service(chunks, facts, edges=edges)

    service.group("chk_survivor", ["chk_target"], by=person())

    fold = dependencies.folds[0]
    assert fold["release"] == ["dep_target", "dep_survivor"]
    assert fold["mint"] == [FoldMint("chk_dependent", "chk_survivor", t1)]


def test_an_equal_instant_survivor_duplicate_keeps_the_existing_edge() -> None:
    chunks = {"chk_survivor": _chunk("chk_survivor"), "chk_target": _chunk("chk_target")}
    facts = {cid: _not_ready_facts() for cid in chunks}
    edges = [
        _edge("chk_dependent", "chk_target", dependency_id="dep_target"),
        _edge("chk_dependent", "chk_survivor", dependency_id="dep_survivor"),
    ]
    service, _, dependencies = _service(chunks, facts, edges=edges)

    service.group("chk_survivor", ["chk_target"], by=person())

    fold = dependencies.folds[0]
    assert fold["release"] == ["dep_target"]
    assert fold["mint"] == []


def test_fold_that_would_close_a_cycle_raises_and_writes_nothing() -> None:
    """The survivor already depends (directly) on ``chk_c``, and ``chk_target`` — being
    folded in — is a standing prerequisite of the survivor's own dependent chain, so
    carrying its edge closes a loop. Refused before any write."""
    chunks = {
        "chk_survivor": _chunk("chk_survivor"),
        "chk_target": _chunk("chk_target"),
        "chk_c": _chunk("chk_c"),
    }
    facts = {cid: _not_ready_facts() for cid in chunks}
    edges = [
        # chk_survivor depends on chk_c, chk_c depends on chk_target: folding chk_target
        # into chk_survivor would carry chk_c -> chk_survivor, closing survivor -> c -> survivor.
        _edge("chk_survivor", "chk_c", dependency_id="dep_survivor_c"),
        _edge("chk_c", "chk_target", dependency_id="dep_c_target"),
    ]
    service, work_refs, dependencies = _service(chunks, facts, edges=edges)

    with pytest.raises(FoldWouldCloseCycle):
        service.group("chk_survivor", ["chk_target"], by=person())

    assert dependencies.folds == []
    assert work_refs.added == []


def test_group_still_refuses_an_unacquired_status_violation_and_writes_nothing() -> None:
    chunks = {"chk_survivor": _chunk("chk_survivor"), "chk_running": _chunk("chk_running")}
    facts = {"chk_survivor": _not_ready_facts(), "chk_running": _running_facts()}
    service, work_refs, dependencies = _service(chunks, facts)

    with pytest.raises(ChunkNotGroupable):
        service.group("chk_survivor", ["chk_running"], by=person())

    assert dependencies.folds == []
    assert work_refs.added == []


def test_group_still_raises_chunk_not_found_for_an_unknown_target_and_writes_nothing() -> None:
    chunks = {"chk_survivor": _chunk("chk_survivor")}
    facts = {"chk_survivor": _not_ready_facts()}
    service, work_refs, dependencies = _service(chunks, facts)

    with pytest.raises(ChunkNotFound):
        service.group("chk_survivor", ["chk_unknown"], by=person())

    assert dependencies.folds == []
    assert work_refs.added == []


def test_the_first_bad_merge_id_in_input_order_raises() -> None:
    chunks = {"chk_survivor": _chunk("chk_survivor"), "chk_running": _chunk("chk_running")}
    facts = {"chk_survivor": _not_ready_facts(), "chk_running": _running_facts()}
    service, _, _ = _service(chunks, facts)

    with pytest.raises(ChunkNotGroupable) as running_first:
        service.group("chk_survivor", ["chk_running", "chk_unknown"], by=person())
    assert running_first.value.chunk_id == "chk_running"

    with pytest.raises(ChunkNotFound) as unknown_first:
        service.group("chk_survivor", ["chk_unknown", "chk_running"], by=person())
    assert unknown_first.value.chunk_id == "chk_unknown"


def test_a_record_without_facts_is_not_found_not_not_groupable() -> None:
    chunks = {"chk_survivor": _chunk("chk_survivor"), "chk_bare": _chunk("chk_bare")}
    facts = {"chk_survivor": _not_ready_facts()}
    service, _, _ = _service(chunks, facts)

    with pytest.raises(ChunkNotFound) as raised:
        service.group("chk_survivor", ["chk_bare"], by=person())
    assert raised.value.chunk_id == "chk_bare"


def test_a_self_id_then_a_duplicate_then_a_valid_id_folds_each_real_target_once() -> None:
    """The survivor's own id and a repeated id are no-ops that never end the scan: the
    valid id after them still folds, once, and the result names the survivor, its status and
    the fold's last ``grouped_id``."""
    chunks = {cid: _chunk(cid) for cid in ("chk_survivor", "chk_a", "chk_b")}
    facts = {cid: _not_ready_facts() for cid in chunks}
    service, work_refs, dependencies = _service(chunks, facts)

    result = service.group("chk_survivor", ["chk_survivor", "chk_a", "chk_a", "chk_b"], by=person())

    assert [fold["chunk_id"] for fold in dependencies.folds] == ["chk_a", "chk_b"]
    assert [chunk_id for chunk_id, _ in work_refs.added] == ["chk_survivor", "chk_survivor"]
    assert result.survivor is chunks["chk_survivor"]
    assert result.status is ChunkStatus.NOT_READY
    assert result.grouped_id == 2


def test_merge_ids_naming_only_the_survivor_fold_nothing_and_carry_no_grouped_id() -> None:
    chunks = {"chk_survivor": _chunk("chk_survivor")}
    service, work_refs, dependencies = _service(chunks, {"chk_survivor": _not_ready_facts()})

    result = service.group("chk_survivor", ["chk_survivor", "chk_survivor"], by=person())

    assert dependencies.fold_calls == 0
    assert work_refs.added == []
    assert result.grouped_id is None


def test_a_merge_id_of_another_project_refuses_the_whole_fold_and_writes_nothing() -> None:
    chunks = {
        "chk_survivor": _chunk("chk_survivor"),
        "chk_same": _chunk("chk_same"),
        "chk_other": _chunk("chk_other", project_id=_BETA),
    }
    facts = {cid: _not_ready_facts() for cid in chunks}
    service, work_refs, dependencies = _service(chunks, facts)

    with pytest.raises(ChunksInDifferentProjects) as raised:
        service.group("chk_survivor", ["chk_same", "chk_other"], by=person())

    refused = raised.value
    assert (refused.survivor_id, refused.chunk_id) == ("chk_survivor", "chk_other")
    assert (refused.survivor_project, refused.chunk_project) == (_ALPHA, _BETA)
    assert dependencies.fold_calls == 0
    assert work_refs.added == []


def test_a_status_refusal_comes_before_the_project_refusal() -> None:
    """Every merge id is admitted by status first: a running chunk of another project is
    refused as not groupable, not as another project's."""
    chunks = {"chk_survivor": _chunk("chk_survivor"), "chk_other": _chunk("chk_other", project_id=_BETA)}
    facts = {"chk_survivor": _not_ready_facts(), "chk_other": _running_facts()}
    service, _, _ = _service(chunks, facts)

    with pytest.raises(ChunkNotGroupable):
        service.group("chk_survivor", ["chk_other"], by=person())


def test_a_hand_built_record_naming_no_project_is_refused_rather_than_folded() -> None:
    chunks = {"chk_survivor": _chunk("chk_survivor"), "chk_bare": _chunk("chk_bare", project_id=None)}
    facts = {cid: _not_ready_facts() for cid in chunks}
    service, work_refs, _ = _service(chunks, facts)

    with pytest.raises(ChunkProjectMissing):
        service.group("chk_survivor", ["chk_bare"], by=person())
    assert work_refs.added == []


def test_group_declares_every_requested_id_before_any_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    chunks = {cid: _chunk(cid) for cid in ("chk_survivor", "chk_a")}
    service, _, _ = _service(chunks, {cid: _not_ready_facts() for cid in chunks})
    declared: list[str] = []

    def lock_set(self: _FakeTransactions, *, chunks: Sequence[str], keys: Sequence[Any]) -> LockedTransaction:
        assert keys == [DEPENDENCIES_LOCK]
        declared.extend(chunks)
        return _TOKEN

    monkeypatch.setattr(_FakeTransactions, "lock_set", lock_set)
    result = service.group("chk_survivor", ["chk_a", "chk_survivor", "chk_a"], by=person())
    assert declared == ["chk_survivor", "chk_a", "chk_survivor", "chk_a"]
    assert result.grouped_id == 1
