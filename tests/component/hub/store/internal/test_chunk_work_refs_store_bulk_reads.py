"""``LiveHolderReads.live_holders`` over ``ChunkWorkRefsStore.holder_candidates`` — ``find_live_holder``'s batched
sibling (component tier).

Proves a grouped holder, a terminal-status holder, and an unheld pointer each
contribute no entry, not ``None``, and that batching stays correct across a lowered
``BATCH_SIZE`` boundary."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import Engine

from tests.support.chunk_stores import ChunkStores
from tests.support.chunk_units import chunk_unit
from tests.support.scaffolding import (
    chunk_stores,
    hub_store_connections,
    migrate_to,
    most_bound_per_statement,
    seed_chunk_record,
    seed_graph,
    seed_promote,
)
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.store import batching as batching_module
from winter_fleet.hub.domain.chunk.live_reads import LiveHolderReads
from winter_fleet.hub.domain.chunk.model import Chunk, WorkRef, decide_close_enqueue
from winter_fleet.hub.store.internal.chunk_rows import record_grouped_row_conn

_T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _store(tmp_path: Path) -> tuple[ChunkStores, Engine]:
    _, engine = migrate_to(tmp_path, "head")
    with engine.begin() as conn:
        seed_graph(conn, "gr_1", at=_T0)
    return chunk_stores(engine, FixedClock(_T0)), engine


def _holders(store: ChunkStores) -> LiveHolderReads:
    return LiveHolderReads(work_refs=store.work_refs, facts=store.facts)


def _mint(store: ChunkStores, chunk_id: str, *, work_refs: list[WorkRef]) -> None:
    seed_chunk_record(store, Chunk(chunk_id=chunk_id, graph_id="gr_1", work_refs=work_refs, minted_at=_T0))


def test_live_holders_matches_find_live_holder_across_live_ephemeral_terminal_and_absent_pointers(
    tmp_path: Path,
) -> None:
    store, engine = _store(tmp_path)
    live_ref = WorkRef(source="default", ref="1")
    grouped_ref = WorkRef(source="default", ref="2")
    terminal_ref = WorkRef(source="default", ref="3")
    absent_ref = WorkRef(source="default", ref="9")

    _mint(store, "ch_live", work_refs=[live_ref])
    seed_promote(store, engine, "ch_live", at=_T0)

    _mint(store, "ch_grouped", work_refs=[grouped_ref])
    with hub_store_connections(engine).write("seed") as conn:
        record_grouped_row_conn(conn, "ch_grouped", grouped_into="ch_live", at=_T0)

    _mint(store, "ch_terminal", work_refs=[terminal_ref])
    seed_promote(store, engine, "ch_terminal", at=_T0)
    with chunk_unit(hub_store_connections(engine), ["ch_terminal"]) as tx:
        store.lifecycle.record_completion(
            "ch_terminal",
            by="op",
            at=_T0,
            close_decision=decide_close_enqueue([terminal_ref], lambda _: True),
            waiting=(),
            transaction=tx,
        )

    pointers = [live_ref, grouped_ref, terminal_ref, absent_ref]
    result = _holders(store).live_holders(pointers)

    assert result == {live_ref: "ch_live"}


def test_live_holders_prefers_a_live_holder_over_an_earlier_terminal_one(tmp_path: Path) -> None:
    """A pointer two chunks each hold — an earlier one now terminal, a later one still
    live — resolves to the live holder, never the terminal one, regardless of id order."""
    store, engine = _store(tmp_path)
    shared_ref = WorkRef(source="default", ref="1")

    _mint(store, "ch_a_terminal", work_refs=[shared_ref])
    seed_promote(store, engine, "ch_a_terminal", at=_T0)
    with chunk_unit(hub_store_connections(engine), ["ch_a_terminal"]) as tx:
        store.lifecycle.record_completion(
            "ch_a_terminal",
            by="op",
            at=_T0,
            close_decision=decide_close_enqueue([shared_ref], lambda _: True),
            waiting=(),
            transaction=tx,
        )

    _mint(store, "ch_b_live", work_refs=[shared_ref])
    seed_promote(store, engine, "ch_b_live", at=_T0)

    assert _holders(store).find_live_holder(shared_ref) == "ch_b_live"
    assert _holders(store).live_holders([shared_ref]) == {shared_ref: "ch_b_live"}


def test_live_holders_of_no_pointers_is_empty(tmp_path: Path) -> None:
    store, _ = _store(tmp_path)

    assert _holders(store).live_holders([]) == {}


def test_live_holders_matches_find_live_holder_across_a_batch_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(batching_module, "BATCH_SIZE", 3)
    store, engine = _store(tmp_path)
    pointers = [WorkRef(source="default", ref=str(i)) for i in range(7)]  # 3 batches of 3, 3, 1
    for i, pointer in enumerate(pointers):
        _mint(store, f"ch_{i}", work_refs=[pointer])
        seed_promote(store, engine, f"ch_{i}", at=_T0)

    result = _holders(store).live_holders(pointers)

    assert result == {pointer: f"ch_{i}" for i, pointer in enumerate(pointers)}


def test_live_holders_batches_the_ephemeral_check_over_its_holders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The holder ids are batched too: a grouped holder past the first batch still drops."""
    monkeypatch.setattr(batching_module, "BATCH_SIZE", 2)
    store, engine = _store(tmp_path)
    pointers = [WorkRef(source="default", ref=str(i)) for i in range(5)]
    chunk_ids = [f"ch_{i}" for i in range(5)]
    for chunk_id, pointer in zip(chunk_ids, pointers, strict=True):
        _mint(store, chunk_id, work_refs=[pointer])
        seed_promote(store, engine, chunk_id, at=_T0)
    with hub_store_connections(engine).write("seed") as conn:
        record_grouped_row_conn(conn, "ch_4", grouped_into="ch_0", at=_T0)
    result: dict[WorkRef, str] = {}

    bound = most_bound_per_statement(engine, lambda: result.update(_holders(store).live_holders(pointers)), chunk_ids)

    assert bound == 2
    assert result == dict(zip(pointers[:4], chunk_ids[:4], strict=True))


def test_live_holders_groups_pointers_by_source_before_batching_refs(tmp_path: Path) -> None:
    """``ref`` alone carries no cross-source uniqueness — two different sources' pointer
    sharing the same ``ref`` string must resolve independently."""
    store, engine = _store(tmp_path)
    ref_a = WorkRef(source="source_a", ref="1")
    ref_b = WorkRef(source="source_b", ref="1")
    _mint(store, "ch_a", work_refs=[ref_a])
    seed_promote(store, engine, "ch_a", at=_T0)
    _mint(store, "ch_b", work_refs=[ref_b])
    seed_promote(store, engine, "ch_b", at=_T0)

    result = _holders(store).live_holders([ref_a, ref_b])

    assert result == {ref_a: "ch_a", ref_b: "ch_b"}
