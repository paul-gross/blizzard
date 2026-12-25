"""Two opposing dependency declarations racing resolve to exactly one commit
(component tier).

``DependencyService`` and ``GroupService`` declare the tenant dependency key alongside their
chunk locks. These tests pause a locked write to exercise the ordering and outcome; SQLite
also serializes writers, so the Postgres driver isolates the keyed lock."""

from __future__ import annotations

import threading
from datetime import datetime
from pathlib import Path
from typing import cast

from tests.support.acts import person
from tests.support.scaffolding import HubHarness, build_hub, ingest
from winter_fleet.hub.domain.chunk.dependencies import (
    DependencyService,
    DependencyWouldCloseCycle,
    PrerequisiteIsEphemeral,
    PrerequisiteScope,
)
from winter_fleet.hub.domain.chunk.model import Chunk, DependencyEdge
from winter_fleet.hub.domain.chunk.ports.dependencies import (
    FoldTarget,
    IReadChunkDependenciesRepository,
    IWriteChunkDependenciesRepository,
)
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction
from winter_fleet.hub.domain.operations.queue import GroupService


def _writable_dependencies(hub: HubHarness) -> IWriteChunkDependenciesRepository:
    """These tests patch the chunk-dependencies store's write method to force the exact
    interleaving the shared lock must serialize."""
    return cast(IWriteChunkDependenciesRepository, hub.default_adapter(IReadChunkDependenciesRepository))


def test_two_opposing_declarations_racing_resolve_to_exactly_one_commit(tmp_path: Path) -> None:
    """``a`` depends on ``b`` and ``b`` depends on ``a``, declared concurrently: the second
    blocks on the shared lock until the first's write lands, then is refused for closing a
    cycle. Without the lock, both would see an empty standing set and both would write."""
    hub = build_hub(tmp_path)
    chunk_a = ingest(hub, [{"source": "default", "ref": "1"}], promote=False)
    chunk_b = ingest(hub, [{"source": "default", "ref": "2"}], promote=False)
    a = hub.default_adapter(IReadChunkRecordRepository).get(chunk_a)
    b = hub.default_adapter(IReadChunkRecordRepository).get(chunk_b)
    assert a is not None
    assert b is not None

    entered_write = threading.Event()
    release_write = threading.Event()
    real_declare = _writable_dependencies(hub).declare

    def _blocking_declare(
        dependent_chunk_id: str, prerequisite_chunk_id: str, *, by: str, at: datetime, transaction: LockedTransaction
    ) -> DependencyEdge:
        # Only the first declaration pauses — blocking both would pass even with the
        # shared lock removed (a surviving mutant, not a proof).
        if dependent_chunk_id == chunk_a:
            entered_write.set()
            assert release_write.wait(timeout=5), "test never released the first declaration's write"
        return real_declare(dependent_chunk_id, prerequisite_chunk_id, by=by, at=at, transaction=transaction)

    _writable_dependencies(hub).declare = _blocking_declare

    first_result: dict[str, object] = {}

    def _declare_a_depends_on_b() -> None:
        first_result["edge"] = hub.default_adapter(DependencyService).declare(
            a, PrerequisiteScope(b.chunk_id), by=person("user:alice")
        )

    first_thread = threading.Thread(target=_declare_a_depends_on_b)
    first_thread.start()
    assert entered_write.wait(timeout=5), "the first declaration never reached its (patched) write"

    second_result: dict[str, object] = {}

    def _declare_b_depends_on_a() -> None:
        try:
            second_result["edge"] = hub.default_adapter(DependencyService).declare(
                b, PrerequisiteScope(a.chunk_id), by=person("user:bob")
            )
        except DependencyWouldCloseCycle as exc:
            second_result["refused"] = exc

    second_thread = threading.Thread(target=_declare_b_depends_on_a)
    second_thread.start()
    second_thread.join(timeout=0.3)
    assert second_thread.is_alive(), (
        "the opposing declaration completed while the first still held the shared lock — not atomic"
    )
    # Nothing has landed yet — the first declaration's write is still paused.
    assert hub.default_adapter(IReadChunkDependenciesRepository).list_standing_edges() == []

    release_write.set()
    first_thread.join(timeout=5)
    second_thread.join(timeout=5)

    assert "edge" in first_result, first_result
    assert "refused" in second_result, second_result
    assert isinstance(second_result["refused"], DependencyWouldCloseCycle)

    standing = hub.default_adapter(IReadChunkDependenciesRepository).list_standing_edges()
    assert len(standing) == 1
    assert standing[0].dependent_chunk_id == chunk_a
    assert standing[0].prerequisite_chunk_id == chunk_b


def test_a_disjoint_cycle_across_four_chunks_is_closed_by_the_shared_lock_not_the_row_lock(tmp_path: Path) -> None:
    """``a`` depends on ``b`` and ``c`` depends on ``d``, declared concurrently — two
    declares whose own row locks share no chunk id at all, since ``{a, b}`` and ``{c, d}``
    are disjoint. Combined with two edges already standing (``b`` depends on ``c``, ``d``
    depends on ``a``), the two new edges would close the four-chunk cycle
    ``a -> b -> c -> d -> a``. Neither declare's own row lock names a chunk the other's
    does, so on Postgres only the shared dependency key closes this pair — the row lock
    cannot. This test tier cannot isolate that contribution on its own, though: SQLite
    admits one writer transaction at a time regardless of which rows it locks, so the
    second declare blocks here even without the dependency key — a probe
    this test alone cannot distinguish from proof. The test proves the correct edge (not a cycle) is the one left standing once both resolve — the
    ordering and outcome an operator would see under either backend."""
    hub = build_hub(tmp_path)
    chunk_a = ingest(hub, [{"source": "default", "ref": "a"}], promote=False)
    chunk_b = ingest(hub, [{"source": "default", "ref": "b"}], promote=False)
    chunk_c = ingest(hub, [{"source": "default", "ref": "c"}], promote=False)
    chunk_d = ingest(hub, [{"source": "default", "ref": "d"}], promote=False)
    a = hub.default_adapter(IReadChunkRecordRepository).get(chunk_a)
    b = hub.default_adapter(IReadChunkRecordRepository).get(chunk_b)
    c = hub.default_adapter(IReadChunkRecordRepository).get(chunk_c)
    d = hub.default_adapter(IReadChunkRecordRepository).get(chunk_d)
    assert a is not None
    assert b is not None
    assert c is not None
    assert d is not None
    hub.default_adapter(DependencyService).declare(
        b, PrerequisiteScope(c.chunk_id), by=person("user:alice")
    )  # b depends on c, already standing
    hub.default_adapter(DependencyService).declare(
        d, PrerequisiteScope(a.chunk_id), by=person("user:alice")
    )  # d depends on a, already standing

    entered_write = threading.Event()
    release_write = threading.Event()
    real_declare = _writable_dependencies(hub).declare

    def _blocking_declare(
        dependent_chunk_id: str, prerequisite_chunk_id: str, *, by: str, at: datetime, transaction: LockedTransaction
    ) -> DependencyEdge:
        # Only the first declaration pauses — blocking both would pass even with the
        # shared lock removed (a surviving mutant, not a proof).
        if dependent_chunk_id == chunk_a:
            entered_write.set()
            assert release_write.wait(timeout=5), "test never released the first declaration's write"
        return real_declare(dependent_chunk_id, prerequisite_chunk_id, by=by, at=at, transaction=transaction)

    _writable_dependencies(hub).declare = _blocking_declare

    first_result: dict[str, object] = {}

    def _declare_a_depends_on_b() -> None:
        first_result["edge"] = hub.default_adapter(DependencyService).declare(
            a, PrerequisiteScope(b.chunk_id), by=person("user:alice")
        )

    first_thread = threading.Thread(target=_declare_a_depends_on_b)
    first_thread.start()
    assert entered_write.wait(timeout=5), "the first declaration never reached its (patched) write"

    second_result: dict[str, object] = {}

    def _declare_c_depends_on_d() -> None:
        try:
            second_result["edge"] = hub.default_adapter(DependencyService).declare(
                c, PrerequisiteScope(d.chunk_id), by=person("user:bob")
            )
        except DependencyWouldCloseCycle as exc:
            second_result["refused"] = exc

    second_thread = threading.Thread(target=_declare_c_depends_on_d)
    second_thread.start()
    second_thread.join(timeout=0.3)
    assert second_thread.is_alive(), (
        "the disjoint declaration completed while the first still held the shared lock — the row lock alone cannot "
        "serialize two declares naming no chunk id in common"
    )
    # Nothing has landed yet — the first declaration's write is still paused.
    assert len(hub.default_adapter(IReadChunkDependenciesRepository).list_standing_edges()) == 2

    release_write.set()
    first_thread.join(timeout=5)
    second_thread.join(timeout=5)

    assert "edge" in first_result, first_result
    assert "refused" in second_result, second_result
    assert isinstance(second_result["refused"], DependencyWouldCloseCycle)

    standing = hub.default_adapter(IReadChunkDependenciesRepository).list_standing_edges()
    assert len(standing) == 3  # the two pre-existing edges, plus a -> b; c -> d was refused


def test_repeated_opposing_declaration_races_never_yield_two_standing_edges(tmp_path: Path) -> None:
    """Many chunk pairs, each raced by two opposing declarations released together through
    a barrier — whichever side wins the shared lock, exactly one edge ever stands."""
    hub = build_hub(tmp_path)
    for i in range(8):
        chunk_x = ingest(hub, [{"source": "default", "ref": f"x{i}"}], promote=False)
        chunk_y = ingest(hub, [{"source": "default", "ref": f"y{i}"}], promote=False)
        x = hub.default_adapter(IReadChunkRecordRepository).get(chunk_x)
        y = hub.default_adapter(IReadChunkRecordRepository).get(chunk_y)
        assert x is not None
        assert y is not None
        start = threading.Barrier(2)
        results: dict[str, object] = {}

        def _x_depends_on_y(
            dep: Chunk = x, prereq: Chunk = y, barrier: threading.Barrier = start, sink: dict[str, object] = results
        ) -> None:
            barrier.wait()
            try:
                sink["x_on_y"] = hub.default_adapter(DependencyService).declare(
                    dep, PrerequisiteScope(prereq.chunk_id), by=person("user:alice")
                )
            except DependencyWouldCloseCycle:
                sink["x_on_y"] = "refused"

        def _y_depends_on_x(
            dep: Chunk = y, prereq: Chunk = x, barrier: threading.Barrier = start, sink: dict[str, object] = results
        ) -> None:
            barrier.wait()
            try:
                sink["y_on_x"] = hub.default_adapter(DependencyService).declare(
                    dep, PrerequisiteScope(prereq.chunk_id), by=person("user:bob")
                )
            except DependencyWouldCloseCycle:
                sink["y_on_x"] = "refused"

        threads = [threading.Thread(target=_x_depends_on_y), threading.Thread(target=_y_depends_on_x)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        outcomes = {results["x_on_y"] == "refused", results["y_on_x"] == "refused"}
        assert outcomes == {True, False}, f"pair {i}: {results}"
        standing = [
            e
            for e in hub.default_adapter(IReadChunkDependenciesRepository).list_standing_edges()
            if e.dependent_chunk_id in (chunk_x, chunk_y) and e.prerequisite_chunk_id in (chunk_x, chunk_y)
        ]
        assert len(standing) == 1, f"pair {i}: {standing}"


def test_a_fold_and_a_racing_declare_naming_its_target_are_serialized_by_the_shared_lock(tmp_path: Path) -> None:
    """``GroupService`` now holds the shared lock for its whole fold, so a declaration naming the folded-away
    chunk as prerequisite blocks mid-fold until the fold's write releases the lock — reached (and paused) almost
    immediately, since this fold carries no edges of its own."""
    hub = build_hub(tmp_path)
    survivor_id = ingest(hub, [{"source": "default", "ref": "survivor"}], promote=False)
    target_id = ingest(hub, [{"source": "default", "ref": "target"}], promote=False)
    dependent_id = ingest(hub, [{"source": "default", "ref": "dependent"}], promote=False)
    dependent = hub.default_adapter(IReadChunkRecordRepository).get(dependent_id)
    target = hub.default_adapter(IReadChunkRecordRepository).get(target_id)
    assert dependent is not None
    assert target is not None

    entered_write = threading.Event()
    release_write = threading.Event()
    real_record_fold = _writable_dependencies(hub).record_fold

    def _blocking_record_fold(
        targets: list[FoldTarget],
        *,
        grouped_into: str,
        by: str,
        at: datetime,
        transaction: LockedTransaction,
    ) -> dict[str, int]:
        entered_write.set()
        assert release_write.wait(timeout=5), "test never released the fold's write"
        return real_record_fold(targets, grouped_into=grouped_into, by=by, at=at, transaction=transaction)

    _writable_dependencies(hub).record_fold = _blocking_record_fold

    fold_result: dict[str, object] = {}

    def _fold_target_into_survivor() -> None:
        fold_result["result"] = hub.default_adapter(GroupService).group(survivor_id, [target_id], by=person())

    fold_thread = threading.Thread(target=_fold_target_into_survivor)
    fold_thread.start()
    assert entered_write.wait(timeout=5), "the fold never reached its (patched) write"

    declare_result: dict[str, object] = {}

    def _declare_dependent_on_target() -> None:
        try:
            declare_result["edge"] = hub.default_adapter(DependencyService).declare(
                dependent, PrerequisiteScope(target.chunk_id), by=person("user:alice")
            )
        except PrerequisiteIsEphemeral as exc:
            declare_result["refused"] = exc

    declare_thread = threading.Thread(target=_declare_dependent_on_target)
    declare_thread.start()
    declare_thread.join(timeout=0.3)
    assert declare_thread.is_alive(), (
        "the racing declaration completed while the fold still held the shared lock — not atomic"
    )

    release_write.set()
    fold_thread.join(timeout=5)
    declare_thread.join(timeout=5)

    assert "result" in fold_result, fold_result
    # Serialized, not merely blocked-then-stale: the declaration resumes only once the fold has fully landed, so it
    # sees `target` already ephemeral and is refused — never a standing edge naming a chunk just grouped away.
    assert "refused" in declare_result, declare_result
    assert isinstance(declare_result["refused"], PrerequisiteIsEphemeral)
