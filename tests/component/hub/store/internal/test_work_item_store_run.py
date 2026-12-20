"""``mint_run`` over the real stores — a routine run's own one-act mint of its item, chunk, and run context
(component tier). Mirrors ``tests/component/hub/store/internal/test_work_item_store.py``'s shape; the chunk lands
``not_ready``, with no promote fact and no queue position."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from tests.support.chunk_stores import ChunkStores
from tests.support.scaffolding import (
    chunk_stores,
    default_project,
    default_urgency,
    hub_store_connections,
    migrated_hub_at,
    seed_chunk,
    seed_graph,
    seed_scope,
)
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.hub.domain.chunk.model import (
    Chunk,
    ErrandMark,
    WorkItemAuthor,
    WorkItemAuthorKind,
    WorkRef,
    mint_chunk,
)
from winter_fleet.hub.domain.chunk.ports.work_refs import work_ref_lock
from winter_fleet.hub.domain.garden.run_mint import mint_run
from winter_fleet.hub.domain.kernel.transactions import Transaction, TransactionMisuse
from winter_fleet.hub.domain.projects.model import ProjectId
from winter_fleet.hub.store.errors import HubStoreError
from winter_fleet.hub.store.internal.run_context_store import RunContextStore
from winter_fleet.hub.store.internal.work_item_store import WorkItemStore
from winter_fleet.hub.store.transactions import HubTransactions

_NOW = datetime(2026, 7, 16, 12, 0, 0, tzinfo=UTC)


def _chunk(engine: Engine, pointer: WorkRef) -> Chunk:
    return mint_chunk(
        [pointer],
        graph_id="gr_1",
        at=_NOW,
        project_id=ProjectId(default_project(engine)),
        urgency_id=default_urgency(engine),
    )


def _write_run(
    items: WorkItemStore,
    chunks: ChunkStores,
    run_context: RunContextStore,
    *,
    chunk: Chunk,
    transaction: Transaction | None = None,
    **fields: Any,
) -> None:
    """:func:`mint_run` in ``transaction``'s unit, else a unit of its own, declaring the chunk's pointer keys."""
    with nullcontext(transaction) if transaction is not None else HubTransactions(items.store).begin() as unit:
        mint_run(
            items,
            chunks.record,
            run_context,
            chunk=chunk,
            transaction=unit.lock_set(keys=[work_ref_lock(pointer) for pointer in chunk.work_refs]),
            **fields,
        )


def _mint(
    items: WorkItemStore,
    chunks: ChunkStores,
    run_context: RunContextStore,
    engine: Engine,
    chunk: Chunk,
    *,
    author: WorkItemAuthor,
    **kwargs: Any,
) -> None:
    _write_run(
        items,
        chunks,
        run_context,
        project_id=default_project(engine),
        pointer=chunk.work_refs[0],
        title="gardening run (full)",
        body="b",
        author=author,
        routine_name="gardening",
        scope_slug="blizzard",
        run_mode="full",
        at=_NOW,
        chunk=chunk,
        **kwargs,
    )


def _stores(tmp_path: Path) -> tuple[WorkItemStore, ChunkStores, RunContextStore, Engine]:
    db_url = f"sqlite:///{tmp_path / 'hub.db'}"
    migrated_hub_at(db_url)
    engine = create_engine_from_url(db_url)
    with engine.begin() as conn:
        seed_graph(conn, "gr_1", at=_NOW)
    conns = hub_store_connections(engine)
    seed_scope(conns, "blizzard", at=_NOW)
    return WorkItemStore(conns), chunk_stores(engine, FixedClock(_NOW)), RunContextStore(conns), engine


def test_item_lands_open_and_carries_the_runs_indexed_values(tmp_path: Path) -> None:
    items, chunks, run_context, engine = _stores(tmp_path)
    pointer = WorkRef(source="hub", ref=items.allocate_ref("hub"))
    chunk = mint_chunk(
        [pointer],
        graph_id="gr_1",
        at=_NOW,
        project_id=ProjectId(default_project(engine)),
        urgency_id=default_urgency(engine),
        default_model=["opus"],
        default_effort="high",
    )

    _write_run(
        items,
        chunks,
        run_context,
        project_id=default_project(engine),
        pointer=pointer,
        title="gardening run (full)",
        body="Routine: gardening (graph: default)",
        author=WorkItemAuthor.user("usr_1"),
        routine_name="gardening",
        scope_slug="blizzard",
        run_mode="full",
        at=_NOW,
        chunk=chunk,
    )

    fetched = items.get("hub", pointer.ref)
    assert fetched is not None
    assert fetched.routine_name == "gardening"
    assert fetched.scope_slug == "blizzard"
    assert fetched.run_mode == "full"
    assert fetched.closed_at is None

    run = run_context.for_chunk(chunk)
    assert run is not None
    assert run.routine_name == "gardening"
    assert run.scope_slug == "blizzard"
    assert run.mode == "full"


def test_chunk_lands_not_ready_carrying_the_routines_defaults(tmp_path: Path) -> None:
    items, chunks, run_context, engine = _stores(tmp_path)
    pointer = WorkRef(source="hub", ref=items.allocate_ref("hub"))
    chunk = mint_chunk(
        [pointer],
        graph_id="gr_1",
        at=_NOW,
        project_id=ProjectId(default_project(engine)),
        urgency_id=default_urgency(engine),
        default_model=["opus"],
        default_effort="high",
    )

    _write_run(
        items,
        chunks,
        run_context,
        project_id=default_project(engine),
        pointer=pointer,
        title="t",
        body="b",
        author=WorkItemAuthor.user("usr_1"),
        routine_name="gardening",
        scope_slug="blizzard",
        run_mode="full",
        at=_NOW,
        chunk=chunk,
    )

    minted = chunks.record.get(chunk.chunk_id)
    assert minted is not None
    assert minted.default_model == ["opus"]
    assert minted.default_effort == "high"
    facts = chunks.facts.load_facts(chunk.chunk_id)
    assert facts is not None
    assert facts.status() == ChunkStatus.NOT_READY
    assert not facts.promoted
    assert chunks.queue.queue_positions([chunk.chunk_id]) == {}


def test_a_failing_write_rolls_back_the_whole_composite(tmp_path: Path) -> None:
    """No window at all (``blizzard-context:/architecture/crash-correctness/hub.md``):
    a ``chunk_id`` collision fails the chunk-rows insert partway through the one
    transaction, and the item row it landed ahead of must not survive either."""
    items, chunks, run_context, engine = _stores(tmp_path)
    with engine.begin() as conn:
        seed_chunk(conn, "ch_collide", graph_id="gr_1", at=_NOW)
    pointer = WorkRef(source="hub", ref=items.allocate_ref("hub"))
    colliding_chunk = Chunk(
        chunk_id="ch_collide",
        graph_id="gr_1",
        work_refs=[pointer],
        minted_at=_NOW,
        project_id=ProjectId(default_project(engine)),
        urgency_id=default_urgency(engine),
    )

    with pytest.raises(HubStoreError):
        _write_run(
            items,
            chunks,
            run_context,
            project_id=default_project(engine),
            pointer=pointer,
            title="t",
            body="b",
            author=WorkItemAuthor.user("usr_1"),
            routine_name="gardening",
            scope_slug="blizzard",
            run_mode="full",
            at=_NOW,
            chunk=colliding_chunk,
        )

    assert items.get("hub", pointer.ref) is None
    collided = chunks.facts.load_facts("ch_collide")
    assert collided is not None
    assert not collided.promoted
    assert run_context.for_chunk(colliding_chunk) is None


def test_a_hand_started_run_carries_no_errand_mark(tmp_path: Path) -> None:
    items, chunks, run_context, engine = _stores(tmp_path)
    chunk = _chunk(engine, WorkRef(source="hub", ref=items.allocate_ref("hub")))

    _mint(items, chunks, run_context, engine, chunk, author=WorkItemAuthor.user("usr_1"))

    run = run_context.for_chunk(chunk)
    assert run is not None
    assert run.errand is None


def test_a_cadence_minted_run_round_trips_its_mark_and_its_author(tmp_path: Path) -> None:
    items, chunks, run_context, engine = _stores(tmp_path)
    pointer = WorkRef(source="hub", ref=items.allocate_ref("hub"))
    chunk = _chunk(engine, pointer)
    author = WorkItemAuthor.cadence("cad_1", "chr_1")

    _mint(
        items,
        chunks,
        run_context,
        engine,
        chunk,
        author=author,
        errand=ErrandMark(cadence_id="cad_1", chore_id="chr_1"),
    )

    run = run_context.for_chunk(chunk)
    assert run is not None
    assert run.errand == ErrandMark(cadence_id="cad_1", chore_id="chr_1")
    fetched = items.get("hub", pointer.ref)
    assert fetched is not None
    assert fetched.author == author
    assert fetched.author.kind is WorkItemAuthorKind.CADENCE


def test_a_supplied_unit_carries_the_write_and_its_rollback_takes_it_back(tmp_path: Path) -> None:
    items, chunks, run_context, engine = _stores(tmp_path)
    transactions = HubTransactions(items.store)
    kept = _chunk(engine, WorkRef(source="hub", ref=items.allocate_ref("hub")))
    dropped = _chunk(engine, WorkRef(source="hub", ref=items.allocate_ref("hub")))

    with transactions.begin() as unit:
        _mint(
            items, chunks, run_context, engine, kept, author=WorkItemAuthor.cadence("cad_1", "chr_1"), transaction=unit
        )
    with pytest.raises(RuntimeError), transactions.begin() as unit:
        _mint(
            items,
            chunks,
            run_context,
            engine,
            dropped,
            author=WorkItemAuthor.cadence("cad_1", "chr_1"),
            transaction=unit,
        )
        raise RuntimeError("abort")

    assert run_context.for_chunk(kept) is not None
    assert chunks.record.get(kept.chunk_id) is not None
    assert items.get("hub", dropped.work_refs[0].ref) is None
    assert chunks.record.get(dropped.chunk_id) is None


def test_a_unit_missing_the_pointers_key_is_refused_and_writes_nothing(tmp_path: Path) -> None:
    items, chunks, run_context, engine = _stores(tmp_path)
    chunk = _chunk(engine, WorkRef(source="hub", ref=items.allocate_ref("hub")))

    with pytest.raises(TransactionMisuse), HubTransactions(items.store).begin() as unit:
        mint_run(
            items,
            chunks.record,
            run_context,
            pointer=chunk.work_refs[0],
            title="t",
            body="b",
            author=WorkItemAuthor.user("usr_1"),
            project_id=default_project(engine),
            routine_name="gardening",
            scope_slug="blizzard",
            run_mode="full",
            at=_NOW,
            chunk=chunk,
            transaction=unit.lock_set(keys=[]),
        )

    assert items.get("hub", chunk.work_refs[0].ref) is None
    assert chunks.record.get(chunk.chunk_id) is None
    assert run_context.for_chunk(chunk) is None
