"""``WorkItemStore`` — the hub-owned work item repository (component tier).

Exercises ``create``/``close``/``get`` through the read/write Protocol split
(``bzh:repository-split``): every write is read back through the read variant alone.
There is no chunkless filing path — a fixture here allocates a ref then
mints item + chunk together in one unit (``mint_item``), mirroring production's own two-step mint."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest
from sqlalchemy import Engine

from tests.support.scaffolding import (
    default_project,
    hub_store_connections,
    migrated_hub_at,
    seed_graph,
    seed_work_item,
)
from tests.support.work_item_units import close_item, work_item_unit
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.foundation.work_items import WorkItemClosure
from winter_fleet.hub.domain.chunk.model import Chunk, HubWorkItem, WorkItemAuthor, WorkRef
from winter_fleet.hub.domain.chunk.ports.work_refs import work_ref_lock
from winter_fleet.hub.domain.kernel.transactions import TransactionMisuse
from winter_fleet.hub.domain.projects.model import ProjectId
from winter_fleet.hub.domain.work_items.editing import mint_item
from winter_fleet.hub.domain.work_items.ports import IReadWorkItemRepository
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.errors import HubStoreError
from winter_fleet.hub.store.internal.chunk_record_store import ChunkRecordStore
from winter_fleet.hub.store.internal.work_item_store import WorkItemStore
from winter_fleet.hub.store.transactions import HubTransactions

_NOW = datetime(2026, 7, 16, 12, 0, 0, tzinfo=UTC)


def _store_and_engine(tmp_path: Path) -> tuple[WorkItemStore, Engine]:
    db_url = f"sqlite:///{tmp_path / 'hub.db'}"
    migrated_hub_at(db_url)
    engine = create_engine_from_url(db_url)
    with engine.begin() as conn:
        seed_graph(conn, "gr_1", at=_NOW)
    return WorkItemStore(hub_store_connections(engine)), engine


def _store(tmp_path: Path) -> WorkItemStore:
    store, _ = _store_and_engine(tmp_path)
    return store


def test_get_of_an_unknown_ref_is_none(tmp_path: Path) -> None:
    reader: IReadWorkItemRepository = _store(tmp_path)
    assert reader.get("hub", "1") is None


def test_create_reads_back_open_with_no_closure(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)

    created = seed_work_item(
        hub_store_connections(engine),
        graph_id="gr_1",
        title="widget is broken",
        body="steps to repro",
        author=WorkItemAuthor.user("usr_1"),
        stated_priority="high",
        at=_NOW,
    )

    reader: IReadWorkItemRepository = store
    fetched = reader.get("hub", created.ref)
    assert fetched is not None
    assert fetched.title == "widget is broken"
    assert fetched.body == "steps to repro"
    assert fetched.author == WorkItemAuthor.user("usr_1")
    assert fetched.stated_priority == "high"
    assert fetched.closed_at is None
    assert fetched.closure is None


def test_create_reads_back_a_fleet_authored_item_s_lineage(tmp_path: Path) -> None:
    """A fleet author's runner/chunk/node lineage round-trips through the JSON
    ``author_payload``, same as a user author's ``user_id`` does."""
    store, engine = _store_and_engine(tmp_path)
    author = WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_source", node_name="triage")

    created = seed_work_item(hub_store_connections(engine), graph_id="gr_1", author=author, at=_NOW)

    reader: IReadWorkItemRepository = store
    fetched = reader.get("hub", created.ref)
    assert fetched is not None
    assert fetched.author == author


def test_list_breaks_a_same_instant_created_at_tie_on_work_item_id(tmp_path: Path) -> None:
    """Two items created at the identical instant still sort deterministically — not an
    artifact of sqlite's rowid-order fallback, which a real (postgres) engine wouldn't
    give a bare ``created_at`` ordering."""
    store, engine = _store_and_engine(tmp_path)
    first = seed_work_item(
        hub_store_connections(engine),
        graph_id="gr_1",
        title="a",
        body="a",
        author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
        stated_priority=None,
        at=_NOW,
    )
    second = seed_work_item(
        hub_store_connections(engine),
        graph_id="gr_1",
        title="b",
        body="b",
        author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
        stated_priority=None,
        at=_NOW,
    )

    expected_order = sorted([first.work_item_id, second.work_item_id], reverse=True)
    assert [item.work_item_id for item in store.list("hub")] == expected_order
    assert [item.work_item_id for item in store.list("hub")] == expected_order  # stable across repeated reads


def test_list_respects_the_limit(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    for i in range(3):
        seed_work_item(
            hub_store_connections(engine),
            graph_id="gr_1",
            title=str(i),
            body="b",
            author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
            stated_priority=None,
            at=_NOW,
        )

    assert len(store.list("hub", limit=2)) == 2


def test_close_is_unset_until_recorded(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    created = seed_work_item(
        hub_store_connections(engine),
        graph_id="gr_1",
        title="a",
        body="a",
        author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
        stated_priority=None,
        at=_NOW,
    )
    reread = store.get("hub", created.ref)
    assert reread is not None
    assert reread.closed_at is None

    closed_at = datetime(2026, 7, 16, 12, 5, 0, tzinfo=UTC)
    closed = close_item(store, "hub", created.ref, closure=WorkItemClosure.WITHDRAWN, at=closed_at)

    assert closed.closed_at == closed_at
    assert closed.closure == WorkItemClosure.WITHDRAWN
    fetched = store.get("hub", created.ref)
    assert fetched is not None
    assert fetched.closed_at == closed_at
    assert fetched.closure == WorkItemClosure.WITHDRAWN


def test_edit_close_and_withdraw_refuse_a_token_not_covering_the_items_key(tmp_path: Path) -> None:
    """Every work-item write checks its unit declared the item's ``work_item_lock``."""
    store, engine = _store_and_engine(tmp_path)
    connections = hub_store_connections(engine)
    created = seed_work_item(
        connections,
        graph_id="gr_1",
        author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
        at=_NOW,
    )
    other = WorkRef(source="hub", ref="other")

    with pytest.raises(TransactionMisuse), work_item_unit(connections, other) as locked:
        store.edit("hub", created.ref, title="t", body="b", stated_priority=None, at=_NOW, transaction=locked)
    with pytest.raises(TransactionMisuse), work_item_unit(connections, other) as locked:
        store.close("hub", created.ref, closure=WorkItemClosure.WITHDRAWN, at=_NOW, transaction=locked)
    with pytest.raises(TransactionMisuse), work_item_unit(connections, other) as locked:
        store.withdraw_open(WorkRef(source="hub", ref=created.ref), at=_NOW, transaction=locked)

    fetched = store.get("hub", created.ref)
    assert fetched is not None and fetched.closure is None


def test_closures_names_each_items_closure_and_omits_a_missing_one(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    connections = hub_store_connections(engine)
    author = WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage")
    open_item = seed_work_item(connections, graph_id="gr_1", author=author, at=_NOW)
    delivered = seed_work_item(connections, graph_id="gr_1", author=author, at=_NOW)
    close_item(store, "hub", delivered.ref, closure=WorkItemClosure.DELIVERED, at=_NOW)
    missing = WorkRef(source="hub", ref="never")

    closures = store.closures([open_item.pointer, delivered.pointer, missing])

    assert closures == {open_item.pointer: None, delivered.pointer: WorkItemClosure.DELIVERED}


# --------------------------------------------------------------------------- #
# ``create`` and the mint pair over it


def _mint_pair(
    store: WorkItemStore, engine: Engine, *, pointer: WorkRef, title: str, body: str, chunk: Chunk
) -> HubWorkItem:
    """:func:`mint_item` over ``store`` and a real chunk-record store, in a unit declaring the chunk's pointer keys."""
    with HubTransactions(store.store).begin() as unit:
        return mint_item(
            store,
            ChunkRecordStore(store.store, FixedClock(_NOW)),
            pointer=pointer,
            title=title,
            body=body,
            author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
            stated_priority=None,
            at=_NOW,
            chunk=chunk,
            transaction=unit.lock_set(keys=[work_ref_lock(p) for p in chunk.work_refs]),
        )


def test_create_writes_only_the_item(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    project = ProjectId(default_project(engine))

    created = store.create(
        pointer=WorkRef(source="hub", ref="1"),
        title="t",
        body="b",
        author=WorkItemAuthor.user("usr_1"),
        stated_priority="high",
        at=_NOW,
        project_id=project,
    )

    assert store.get("hub", "1") == created
    assert created.project_id == project
    assert created.stated_priority == "high"
    scoped = hub_store_connections(engine)
    with engine.begin() as conn:
        assert conn.execute(scoped.select(s.chunks)).all() == []
        assert conn.execute(scoped.select(s.chunk_work_refs)).all() == []


def test_the_mint_pair_inserts_the_item_and_the_chunk_rows_together(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    pointer = WorkRef(source="hub", ref="1")
    chunk = Chunk(
        chunk_id="ch_1",
        graph_id="gr_1",
        work_refs=[pointer],
        minted_at=_NOW,
        project_id=ProjectId(default_project(engine)),
    )

    created = _mint_pair(store, engine, pointer=pointer, title="widget is broken", body="steps to repro", chunk=chunk)

    assert created.source == "hub"
    assert created.ref == "1"
    fetched = store.get("hub", "1")
    assert fetched is not None
    assert fetched.title == "widget is broken"

    scoped = hub_store_connections(engine)
    with engine.begin() as conn:
        chunk_rows = conn.execute(scoped.select(s.chunks)).all()
        assert [row.chunk_id for row in chunk_rows] == ["ch_1"]
        assert chunk_rows[0].graph_id == "gr_1"
        ref_rows = conn.execute(scoped.select(s.chunk_work_refs)).all()
        assert [(row.chunk_id, row.source, row.ref) for row in ref_rows] == [("ch_1", "hub", "1")]


def test_the_mint_pair_rolls_back_the_item_and_the_chunk_rows_on_a_failing_chunk_write(tmp_path: Path) -> None:
    """A store failure inside the mint pair's unit leaves no row durable — proven against
    the real engine, since a rollback is not observable through a seam double."""
    store, engine = _store_and_engine(tmp_path)
    # The second pointer's NOT NULL `ref` fails the write only once the `chunks` row has
    # landed, so the rollback under test covers all three tables, not the item row alone.
    pointer = WorkRef(source="hub", ref="1")
    bad = WorkRef(source="hub", ref=cast(str, None))
    chunk = Chunk(
        chunk_id="ch_1",
        graph_id="gr_1",
        work_refs=[pointer, bad],
        minted_at=_NOW,
        project_id=ProjectId(default_project(engine)),
    )

    with pytest.raises(HubStoreError):
        _mint_pair(store, engine, pointer=pointer, title="t", body="b", chunk=chunk)

    assert store.get("hub", "1") is None
    scoped = hub_store_connections(engine)
    with engine.begin() as conn:
        assert conn.execute(scoped.select(s.chunks)).all() == []
        assert conn.execute(scoped.select(s.chunk_work_refs)).all() == []


def test_allocate_ref_is_monotonic_and_never_reused(tmp_path: Path) -> None:
    store = _store(tmp_path)

    first = store.allocate_ref("hub")
    second = store.allocate_ref("hub")

    assert first != second
    assert int(second) > int(first)
