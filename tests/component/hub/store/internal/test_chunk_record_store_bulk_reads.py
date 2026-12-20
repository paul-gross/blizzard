"""``ChunkRecordStore``'s batch reads — ``get_many``, ``graph_id_of_many``, and
``list_ready``/``list_not_ready``'s required ``statuses`` (component tier).

Proves each batch read matches its singular sibling for a normal, ephemeral, and unminted
id, stays correct across a lowered ``BATCH_SIZE`` boundary, and that filtering over a
given ``statuses`` map costs no more than ``list_all`` alone — no facts collaborator."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import Engine

from tests.support.chunk_stores import ChunkStores
from tests.support.chunk_units import chunk_unit
from tests.support.scaffolding import (
    capture_statements,
    chunk_stores,
    count_queries,
    explain_query_plan,
    hub_store_connections,
    migrate_to,
    seed_chunk_record,
    seed_graph,
    seed_promote,
)
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.store import batching as batching_module
from winter_fleet.hub.domain.chunk.model import Chunk, WorkRef
from winter_fleet.hub.domain.chunk.ports.queue import QueueList
from winter_fleet.hub.domain.chunk.ports.record import QueueKey
from winter_fleet.hub.store.internal.chunk_rows import record_deleted_row, record_grouped_row_conn

_T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _store(tmp_path: Path) -> tuple[ChunkStores, Engine]:
    _, engine = migrate_to(tmp_path, "head")
    with engine.begin() as conn:
        seed_graph(conn, "gr_1", at=_T0)
    return chunk_stores(engine, FixedClock(_T0)), engine


def _mint(store: ChunkStores, chunk_id: str, *, work_refs: list[WorkRef] | None = None) -> None:
    seed_chunk_record(store, Chunk(chunk_id=chunk_id, graph_id="gr_1", work_refs=work_refs or [], minted_at=_T0))


def test_get_many_matches_get_across_a_normal_ephemeral_and_unknown_id(tmp_path: Path) -> None:
    store, engine = _store(tmp_path)
    _mint(store, "ch_live", work_refs=[WorkRef(source="default", ref="1")])
    _mint(store, "ch_grouped")
    with hub_store_connections(engine).write("seed") as conn:
        record_grouped_row_conn(conn, "ch_grouped", grouped_into="ch_live", at=_T0)
    _mint(store, "ch_deleted")
    with hub_store_connections(engine).write("seed") as conn:
        record_deleted_row(conn, "ch_deleted", by="op", at=_T0)

    result = store.record.get_many(["ch_live", "ch_grouped", "ch_deleted", "ch_never_minted"])

    assert set(result) == {"ch_live"}
    assert result["ch_live"] == store.record.get("ch_live")


def test_records_for_on_a_locked_handle_matches_record_per_id(tmp_path: Path) -> None:
    store, engine = _store(tmp_path)
    _mint(store, "ch_live", work_refs=[WorkRef(source="default", ref="1")])
    _mint(store, "ch_grouped")
    with hub_store_connections(engine).write("seed") as conn:
        record_grouped_row_conn(conn, "ch_grouped", grouped_into="ch_live", at=_T0)

    with chunk_unit(hub_store_connections(engine), ["ch_live", "ch_grouped"]) as tx:
        result = store.record.get_many(["ch_live", "ch_grouped", "ch_never_minted"], transaction=tx)
        assert set(result) == {"ch_live"}
        assert result["ch_live"] == store.record.get("ch_live", transaction=tx)
        assert store.record.get_many([], transaction=tx) == {}


def test_get_many_of_no_ids_is_empty(tmp_path: Path) -> None:
    store, _ = _store(tmp_path)

    assert store.record.get_many([]) == {}


def test_get_many_matches_get_across_a_batch_boundary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(batching_module, "BATCH_SIZE", 3)
    store, _ = _store(tmp_path)
    ids = [f"ch_batch_{i}" for i in range(7)]  # 3 batches of size 3, 3, 1 under the lowered cap
    for chunk_id in ids:
        _mint(store, chunk_id, work_refs=[WorkRef(source="default", ref=chunk_id)])

    result = store.record.get_many(ids)

    assert set(result) == set(ids)
    for chunk_id in ids:
        assert result[chunk_id] == store.record.get(chunk_id)


def test_graph_id_of_many_matches_per_id_resolution_across_ephemeral_and_unknown_ids(tmp_path: Path) -> None:
    store, engine = _store(tmp_path)
    _mint(store, "ch_live")
    _mint(store, "ch_grouped")
    with hub_store_connections(engine).write("seed") as conn:
        record_grouped_row_conn(conn, "ch_grouped", grouped_into="ch_live", at=_T0)

    result = store.record.graph_id_of_many(["ch_live", "ch_grouped", "ch_never_minted"])

    assert result == {"ch_live": "gr_1"}


def test_graph_id_of_many_matches_across_a_batch_boundary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(batching_module, "BATCH_SIZE", 3)
    store, _ = _store(tmp_path)
    ids = [f"ch_batch_{i}" for i in range(7)]
    for chunk_id in ids:
        _mint(store, chunk_id)

    result = store.record.graph_id_of_many(ids)

    assert result == dict.fromkeys(ids, "gr_1")


def test_list_page_excludes_ephemeral_ids_across_a_batch_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(batching_module, "BATCH_SIZE", 3)
    store, engine = _store(tmp_path)
    ids = [f"ch_batch_{i}" for i in range(7)]  # 3 batches of size 3, 3, 1 under the lowered cap
    for chunk_id in ids:
        _mint(store, chunk_id)
    grouped = {"ch_batch_1", "ch_batch_4"}
    with hub_store_connections(engine).write("seed") as conn:
        for chunk_id in grouped:
            record_grouped_row_conn(conn, chunk_id, grouped_into="ch_batch_0", at=_T0)

    page = store.record.list_page(limit=len(ids))

    assert {c.chunk_id for c in page.chunks} == set(ids) - grouped
    assert page.next_cursor is None


def test_list_ready_and_list_not_ready_filter_by_the_given_statuses(tmp_path: Path) -> None:
    store, engine = _store(tmp_path)
    _mint(store, "ch_ready")
    seed_promote(store, engine, "ch_ready", at=_T0)
    _mint(store, "ch_not_ready")

    statuses = store.facts.load_live_statuses()

    assert [c.chunk_id for c in store.record.list_ready(statuses=statuses)] == ["ch_ready"]
    assert [c.chunk_id for c in store.record.list_not_ready(statuses=statuses)] == ["ch_not_ready"]


def test_list_ready_with_statuses_issues_no_statement_against_the_facts_seam(tmp_path: Path) -> None:
    store, engine = _store(tmp_path)
    _mint(store, "ch_ready")
    seed_promote(store, engine, "ch_ready", at=_T0)
    _mint(store, "ch_not_ready")
    statuses = store.facts.load_live_statuses()

    # The baseline: `list_all`'s own cost alone, with no facts read at all — supplying
    # `statuses` must not add a single statement beyond it.
    baseline = count_queries(engine, store.record.list_all)
    with_statuses = count_queries(engine, lambda: store.record.list_ready(statuses=statuses))

    assert with_statuses == baseline


@pytest.mark.parametrize("list_", [QueueList.READY, QueueList.NOT_READY])
def test_queue_keys_matches_the_listed_members_across_ephemeral_ids_and_a_batch_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, list_: QueueList
) -> None:
    monkeypatch.setattr(batching_module, "BATCH_SIZE", 3)
    store, engine = _store(tmp_path)
    ids = [f"ch_batch_{i}" for i in range(7)]
    for chunk_id in [*ids, "ch_other_list"]:
        _mint(store, chunk_id, work_refs=[WorkRef(source="default", ref=chunk_id)])
    for chunk_id in ids if list_ is QueueList.READY else ["ch_other_list"]:
        seed_promote(store, engine, chunk_id, at=_T0)
    statuses = store.facts.load_live_statuses()
    # Gone after the caller derived `statuses`, so the keys read is what has to exclude them.
    with hub_store_connections(engine).write("seed") as conn:
        record_grouped_row_conn(conn, "ch_batch_1", grouped_into="ch_batch_0", at=_T0)
        record_deleted_row(conn, "ch_batch_4", by="op", at=_T0)

    keys = store.record.queue_keys(list_, statuses=statuses)

    listed = store.record.list_ready if list_ is QueueList.READY else store.record.list_not_ready
    members = listed(statuses=statuses)
    assert {m.chunk_id for m in members} == set(ids) - {"ch_batch_1", "ch_batch_4"}
    assert sorted(keys, key=lambda k: k.chunk_id) == [
        QueueKey(chunk_id=m.chunk_id, project_id=m.project_id, minted_at=m.minted_at)
        for m in sorted(members, key=lambda m: m.chunk_id)
    ]


def test_queue_keys_of_an_empty_list_is_empty(tmp_path: Path) -> None:
    store, _ = _store(tmp_path)

    assert store.record.queue_keys(QueueList.READY, statuses={}) == []


def test_queue_keys_reads_the_ephemeral_set_once_per_statement_not_once_per_member(tmp_path: Path) -> None:
    """Neither ephemeral table indexes ``chunk_id``, so a correlated ``NOT EXISTS`` walks the tenant's whole grouped
    and deleted history once per member; an uncorrelated ``NOT IN`` reads it once per statement. Row and statement
    counts cannot see that walk."""
    store, engine = _store(tmp_path)
    _mint(store, "ch_live")
    statuses = store.facts.load_live_statuses()

    with capture_statements(engine) as statements:
        store.record.queue_keys(QueueList.NOT_READY, statuses=statuses)

    plan = [row.detail for sql, parameters in statements for row in explain_query_plan(engine, sql, parameters)]
    assert any("chunk_deleted" in detail for detail in plan)
    assert not [detail for detail in plan if "CORRELATED" in detail]


def test_environments_wanted_round_trips_all_record_reads(tmp_path: Path) -> None:
    store, engine = _store(tmp_path)
    seed_chunk_record(
        store, Chunk(chunk_id="ch_demand", graph_id="gr_1", work_refs=[], minted_at=_T0, environments_wanted=3)
    )
    chunk = store.record.get("ch_demand")
    assert chunk is not None and chunk.environments_wanted == 3
    assert store.record.get_many(["ch_demand"])["ch_demand"].environments_wanted == 3
    assert store.record.list_all()[0].environments_wanted == 3
    assert store.record.list_page(limit=10).chunks[0].environments_wanted == 3
    with chunk_unit(hub_store_connections(engine), ["ch_demand"]) as tx:
        store.record.set_environments_wanted("ch_demand", environments_wanted=5, transaction=tx)
    updated = store.record.get("ch_demand")
    assert updated is not None and updated.environments_wanted == 5
