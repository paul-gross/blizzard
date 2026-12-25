"""Chunk delete (component tier) — ``DeleteService`` driven against a real,
migrated store. Every case here reaches the domain service and the stores directly, the
way ``tests/component/hub/work_sources/internal/test_hub_work_source.py`` drives ``WorkItemEditService`` directly — the
``DELETE /chunks/{id}`` route itself is covered over HTTP by
``tests/component/hub/api/test_chunks_delete.py``."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine

from tests.support.acts import RecordedActs, person
from tests.support.chunk_stores import ChunkStores
from tests.support.scaffolding import (
    build_hub,
    chunk_stores,
    chunk_unit,
    hub_store_connections,
    migrate_to,
    pointer_token,
    seed_chunk_record,
    seed_graph,
    seed_promote,
    seed_work_item,
)
from tests.support.work_item_units import close_item
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.work_items import WorkItemClosure
from winter_fleet.hub.domain.chunk.errors import ChunkNotFound
from winter_fleet.hub.domain.chunk.live_reads import LiveHolderReads
from winter_fleet.hub.domain.chunk.model import Chunk, PendingCloseIntent, WorkItemAuthor, WorkRef, decide_close_enqueue
from winter_fleet.hub.domain.chunk.ports.dependencies import DEPENDENCIES_LOCK
from winter_fleet.hub.domain.chunk.ports.fence import EpochAdmission
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction
from winter_fleet.hub.domain.operations.delete import ChunkHasDependents, ChunkNotDeletable, DeleteService
from winter_fleet.hub.domain.runners.route import Route
from winter_fleet.hub.store.internal.chunk_rows import record_grouped_row_conn
from winter_fleet.hub.store.internal.work_item_store import WorkItemStore
from winter_fleet.hub.store.transactions import HubTransactions

_T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _at(seconds: int) -> datetime:
    return _T0 + timedelta(seconds=seconds)


def _stores(tmp_path: Path) -> tuple[ChunkStores, WorkItemStore, DeleteService, Engine]:
    _, engine = migrate_to(tmp_path, "head")
    with engine.begin() as conn:
        seed_graph(conn, "gr_1", at=_T0)
    clock = FixedClock(_T0)
    store = hub_store_connections(engine)
    chunks = chunk_stores(engine, clock)
    items = WorkItemStore(store)
    delete = DeleteService(
        items=items,
        clock=clock,
        facts=chunks.facts,
        record=chunks.record,
        dependencies=chunks.dependencies,
        transactions=HubTransactions(store),
        acts=RecordedActs(),
    )
    return chunks, items, delete, engine


def _mint(chunks: ChunkStores, chunk_id: str, *, work_refs: list[WorkRef] | None = None) -> Chunk:
    chunk = Chunk(chunk_id=chunk_id, graph_id="gr_1", work_refs=work_refs or [], minted_at=_T0)
    seed_chunk_record(chunks, chunk)
    return chunk


# --- a deleted chunk is gone from every read (the widened ephemeral-id set) -------


def test_delete_removes_the_chunk_from_every_read(tmp_path: Path) -> None:
    chunks, _, delete, engine = _stores(tmp_path)
    pointer = WorkRef(source="default", ref="1")
    chunk = _mint(chunks, "ch_1", work_refs=[pointer])
    with chunk_unit(hub_store_connections(engine), "ch_1") as tx:
        chunks.artifacts.record_hub_artifact(
            "ch_1",
            node_id="nd_deliver",
            node_name="deliver",
            epoch=1,
            name="merged/widget",
            content="sha",
            at=_T0,
            admission=EpochAdmission.AT_OR_ABOVE,
            terminal=False,
            close_decision=decide_close_enqueue([pointer], lambda _: True),
            transaction=tx,
        )
    # Sanity: landed and carrying a pending intent *before* the delete — proves the
    # post-delete emptiness below is the ephemeral exclusion at work, not a
    # vacuously-empty read.
    assert chunks.delivery.pending_close_intents() == [PendingCloseIntent(chunk_id="ch_1", ref=pointer)]

    delete.delete(chunk, by=person("operator"))

    assert chunks.record.get("ch_1") is None
    assert chunks.facts.load_facts("ch_1") is None
    assert chunks.record.list_all() == []
    holders = LiveHolderReads(work_refs=chunks.work_refs, facts=chunks.facts)
    assert holders.find_live_holder(pointer) is None
    assert holders.live_work_refs() == {}
    assert chunks.delivery.pending_close_intents() == []


def test_a_grouped_chunk_is_excluded_from_pending_close_intents(tmp_path: Path) -> None:
    chunks, _, _, engine = _stores(tmp_path)
    pointer = WorkRef(source="default", ref="1")
    _mint(chunks, "ch_1")
    _mint(chunks, "ch_2", work_refs=[pointer])
    with chunk_unit(hub_store_connections(engine), "ch_2") as unit:
        chunks.artifacts.record_hub_artifact(
            "ch_2",
            node_id="nd_deliver",
            node_name="deliver",
            epoch=1,
            name="merged/widget",
            content="sha",
            at=_T0,
            admission=EpochAdmission.AT_OR_ABOVE,
            terminal=False,
            close_decision=decide_close_enqueue([pointer], lambda _: True),
            transaction=unit,
        )
    assert chunks.delivery.pending_close_intents() == [PendingCloseIntent(chunk_id="ch_2", ref=pointer)]

    with hub_store_connections(engine).write("seed") as conn:
        record_grouped_row_conn(conn, "ch_2", grouped_into="ch_1", at=_at(1))

    assert chunks.delivery.pending_close_intents() == []


# --- refusal at every status outside PRE_CLAIM_STATUSES, success at both members ---


def _make_running(chunks: ChunkStores, engine: Engine, chunk_id: str) -> None:
    with chunk_unit(hub_store_connections(engine), chunk_id) as tx:
        chunks.route.record_route(
            Route(chunk_id=chunk_id, runner_id="r1", workspace_id="w1", environment_ids=[], created_at=_T0),
            token_hash="deadbeef",
            at=_T0,
            transaction=tx,
            step_node_id=None,
        )


def _make_paused(chunks: ChunkStores, engine: Engine, chunk_id: str) -> None:
    chunks.lifecycle.record_pause(chunk_id, paused=True, by="alice", at=_T0)


def _make_needs_human(chunks: ChunkStores, engine: Engine, chunk_id: str) -> None:
    with chunk_unit(hub_store_connections(engine), chunk_id) as tx:
        chunks.escalations.record_escalation(
            chunk_id,
            epoch=1,
            takeover_command="cd x && resume",
            at=_T0,
            admission=EpochAdmission.AT_OR_ABOVE,
            terminal=False,
            cause=None,
            detail=None,
            transaction=tx,
        )


def _make_waiting_on_human(chunks: ChunkStores, engine: Engine, chunk_id: str) -> None:
    with chunk_unit(hub_store_connections(engine), chunk_id) as tx:
        chunks.questions.record_question(
            question_id="qn_1",
            chunk_id=chunk_id,
            node_id="nd_a",
            session_id=None,
            runner_id="r1",
            epoch=1,
            question="continue?",
            options=[],
            asked_at=_T0,
            admission=EpochAdmission.AT_OR_ABOVE,
            terminal=False,
            transaction=tx,
        )


def _make_stopped(chunks: ChunkStores, engine: Engine, chunk_id: str) -> None:
    with chunk_unit(hub_store_connections(engine), chunk_id) as tx:
        chunks.lifecycle.record_stop(chunk_id, by="alice", at=_at(0), waiting=(), transaction=tx)


def _make_done(chunks: ChunkStores, engine: Engine, chunk_id: str) -> None:
    with chunk_unit(hub_store_connections(engine), chunk_id) as tx:
        chunks.lifecycle.record_completion(
            chunk_id,
            by="alice",
            at=_at(0),
            close_decision=decide_close_enqueue([], lambda _: True),
            waiting=(),
            transaction=tx,
        )


@pytest.mark.parametrize(
    "driver,expected_status",
    [
        (_make_running, "running"),
        (_make_paused, "paused"),
        (_make_needs_human, "needs_human"),
        (_make_waiting_on_human, "waiting_on_human"),
        (_make_stopped, "stopped"),
        (_make_done, "done"),
    ],
    ids=["running", "paused", "needs_human", "waiting_on_human", "stopped", "done"],
)
def test_delete_refuses_every_status_outside_groupable(
    tmp_path: Path, driver: Callable[[ChunkStores, Engine, str], None], expected_status: str
) -> None:
    chunks, _, delete, engine = _stores(tmp_path)
    chunk = _mint(chunks, "ch_1")
    driver(chunks, engine, "ch_1")

    with pytest.raises(ChunkNotDeletable) as excinfo:
        delete.delete(chunk, by=person("operator"))

    assert excinfo.value.chunk_id == "ch_1"
    detail = str(excinfo.value)
    assert "ch_1" in detail
    assert expected_status in detail
    assert chunks.record.get("ch_1") is not None  # refused — nothing written, the chunk stands


def test_delete_succeeds_at_not_ready_and_ready(tmp_path: Path) -> None:
    chunks, _, delete, engine = _stores(tmp_path)
    not_ready = _mint(chunks, "ch_1")
    ready = _mint(chunks, "ch_2")
    seed_promote(chunks, engine, "ch_2", at=_T0)

    delete.delete(not_ready, by=person("operator"))
    delete.delete(ready, by=person("operator"))

    assert chunks.record.get("ch_1") is None
    assert chunks.record.get("ch_2") is None


# --- the activity feed: the deletion row, its actor, and nothing else for that chunk


def test_activity_feed_shows_the_deletion_with_its_actor_and_no_other_row(tmp_path: Path) -> None:
    chunks, _, delete, engine = _stores(tmp_path)
    chunk = _mint(chunks, "ch_1")
    seed_promote(chunks, engine, "ch_1", at=_at(1))  # a row that would otherwise show for ch_1

    delete.delete(chunk, by=person("paul"))

    rows = [r for r in chunks.events.activity_facts_since(_T0, limit=50) if r.chunk_id == "ch_1"]
    assert len(rows) == 1
    row = rows[0]
    assert row.type == "chunk-changed"
    assert row.cause == "deleted"
    assert row.by == "paul"
    assert row.key.startswith("chunk_deleted:")


def test_activity_feed_leaves_a_grouped_chunks_history_showing(tmp_path: Path) -> None:
    """Only ``deleted`` chunk ids are excluded from the feed's other blocks — a
    grouped chunk's history is existing, unchanged behavior."""
    chunks, _, _, engine = _stores(tmp_path)
    _mint(chunks, "ch_1")
    _mint(chunks, "ch_2")
    with hub_store_connections(engine).write("seed") as conn:
        record_grouped_row_conn(conn, "ch_2", grouped_into="ch_1", at=_at(1))

    rows = [r for r in chunks.events.activity_facts_since(_T0, limit=50) if r.chunk_id == "ch_2"]
    causes = {r.cause for r in rows}
    assert "minted" in causes
    assert "grouped" in causes


# --- only the chunk's open hub: pointer(s) are withdrawn; a forge: pointer stands


def test_delete_withdraws_only_open_hub_pointers_leaving_a_forge_pointer_untouched(tmp_path: Path) -> None:
    chunks, items, delete, engine = _stores(tmp_path)
    item = seed_work_item(hub_store_connections(engine), graph_id="gr_1", author=WorkItemAuthor.user("u_1"), at=_T0)
    chunk_id = f"ch_{item.ref}"
    forge_pointer = WorkRef(source="forge", ref="99")
    with chunk_unit(hub_store_connections(engine), chunk_id) as tx:
        chunks.work_refs.add_work_refs(chunk_id, [forge_pointer], at=_T0, transaction=tx)
    mixed = chunks.record.get(chunk_id)
    assert mixed is not None
    assert {r.source for r in mixed.work_refs} == {"hub", "forge"}

    delete.delete(mixed, by=person("operator"))

    closed = items.get("hub", item.ref)
    assert closed is not None and closed.closure == WorkItemClosure.WITHDRAWN
    assert items.get("forge", "99") is None  # never a work_items row — untouched, not erroneously closed
    assert chunks.record.get(chunk_id) is None


def test_delete_leaves_an_already_closed_hub_items_closure_and_closed_at_unchanged(tmp_path: Path) -> None:
    """A delivery that closed the held item first stands: the delete reads its closure under the item's key and
    writes nothing to it."""
    chunks, items, delete, engine = _stores(tmp_path)
    item = seed_work_item(hub_store_connections(engine), graph_id="gr_1", author=WorkItemAuthor.user("u_1"), at=_T0)
    close_item(items, "hub", item.ref, closure=WorkItemClosure.DELIVERED, at=_T0)
    chunk = chunks.record.get(f"ch_{item.ref}")
    assert chunk is not None

    delete.delete(chunk, by=person("operator"))

    row = items.get("hub", item.ref)
    assert row is not None
    assert row.closure is WorkItemClosure.DELIVERED
    assert row.closed_at == _T0
    assert chunks.record.get(chunk.chunk_id) is None


def test_failure_after_withdrawal_rolls_back_all_delete_writes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    chunks, items, delete, engine = _stores(tmp_path)
    item = seed_work_item(hub_store_connections(engine), graph_id="gr_1", author=WorkItemAuthor.user("u_1"), at=_T0)
    chunk = chunks.record.get(f"ch_{item.ref}")
    assert chunk is not None
    _mint(chunks, "ch_prereq")
    with chunk_unit(hub_store_connections(engine), chunk.chunk_id, "ch_prereq", keys=[DEPENDENCIES_LOCK]) as tx:
        chunks.dependencies.declare(chunk.chunk_id, "ch_prereq", by="author", at=_T0, transaction=tx)
    original = items.withdraw_open

    def fail_after_withdraw(pointer: WorkRef, *, at: datetime, transaction: LockedTransaction) -> None:
        original(pointer, at=at, transaction=transaction)
        raise RuntimeError("injected failure")

    monkeypatch.setattr(items, "withdraw_open", fail_after_withdraw)
    with pytest.raises(RuntimeError, match="injected failure"):
        delete.delete(chunk, by=person("operator"))

    assert chunks.record.get(chunk.chunk_id) is not None
    assert chunks.dependencies.standing_edge(chunk.chunk_id, "ch_prereq") is not None
    persisted = items.get("hub", item.ref)
    assert persisted is not None and persisted.closure is None
    assert not [
        row
        for row in chunks.events.activity_facts_since(_T0, limit=50)
        if row.chunk_id == chunk.chunk_id and row.cause == "deleted"
    ]


# --- idempotent-by-guard: a repeated direct delete writes nothing a second time ----


def test_repeated_delete_writes_nothing_a_second_time(tmp_path: Path) -> None:
    chunks, _, delete, _ = _stores(tmp_path)
    chunk = _mint(chunks, "ch_1")

    first_id = delete.delete(chunk, by=person("operator"))
    with pytest.raises(ChunkNotFound):
        delete.delete(chunk, by=person("operator"))

    rows = [
        r for r in chunks.events.activity_facts_since(_T0, limit=50) if r.chunk_id == "ch_1" and r.cause == "deleted"
    ]
    assert len(rows) == 1
    assert rows[0].key == f"chunk_deleted:{first_id}"


# --- assumption 13 (standing, unchanged) — re-ingest after delete -----------------


def test_reingest_after_delete_a_forge_pointer_mints_a_fresh_chunk_reading_normally(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    pointer = {"source": "default", "ref": "1"}
    first = hub.client.post("/api/chunks", json={"tokens": [pointer_token(pointer)]}).json()
    hub_store = hub_store_connections(hub.engine)
    chunks = chunk_stores(hub.engine, hub.clock)
    items = WorkItemStore(hub_store)
    delete = DeleteService(
        items=items,
        clock=hub.clock,
        facts=chunks.facts,
        record=chunks.record,
        dependencies=chunks.dependencies,
        transactions=HubTransactions(hub_store_connections(hub.engine)),
        acts=RecordedActs(),
    )
    chunk = chunks.record.get(first["chunk_id"])
    assert chunk is not None
    delete.delete(chunk, by=person("operator"))

    second = hub.client.post("/api/chunks", json={"tokens": [pointer_token(pointer)]})
    assert second.status_code == 201, second.text
    new_chunk_id = second.json()["chunk_id"]
    assert new_chunk_id != first["chunk_id"]

    entries = hub.client.get(f"/api/chunks/{new_chunk_id}/work-items").json()["items"]
    assert len(entries) == 1
    assert entries[0]["error"] is None
    assert entries[0]["title"] == "issue title"


# --- a standing dependency edge and delete -----------------------------


def test_delete_refuses_a_chunk_that_is_a_standing_prerequisite(tmp_path: Path) -> None:
    chunks, _, delete, engine = _stores(tmp_path)
    prerequisite = _mint(chunks, "ch_prereq")
    _mint(chunks, "ch_dependent")
    with chunk_unit(hub_store_connections(engine), "ch_dependent", "ch_prereq", keys=[DEPENDENCIES_LOCK]) as tx:
        chunks.dependencies.declare("ch_dependent", "ch_prereq", by="operator", at=_T0, transaction=tx)

    with pytest.raises(ChunkHasDependents) as excinfo:
        delete.delete(prerequisite, by=person("operator"))

    assert excinfo.value.dependent_chunk_ids == ["ch_dependent"]
    assert chunks.record.get("ch_prereq") is not None


def test_delete_the_dependent_instead_succeeds_and_releases_its_outgoing_edge(tmp_path: Path) -> None:
    chunks, _, delete, engine = _stores(tmp_path)
    _mint(chunks, "ch_prereq")
    dependent = _mint(chunks, "ch_dependent")
    with chunk_unit(hub_store_connections(engine), "ch_dependent", "ch_prereq", keys=[DEPENDENCIES_LOCK]) as tx:
        chunks.dependencies.declare("ch_dependent", "ch_prereq", by="operator", at=_T0, transaction=tx)

    delete.delete(dependent, by=person("operator"))

    assert chunks.record.get("ch_dependent") is None
    assert chunks.dependencies.standing_edge("ch_dependent", "ch_prereq") is None


def test_delete_succeeds_once_the_blocking_edge_is_released_first(tmp_path: Path) -> None:
    chunks, _, delete, engine = _stores(tmp_path)
    prerequisite = _mint(chunks, "ch_prereq")
    _mint(chunks, "ch_dependent")
    with chunk_unit(hub_store_connections(engine), "ch_dependent", "ch_prereq", keys=[DEPENDENCIES_LOCK]) as tx:
        chunks.dependencies.declare("ch_dependent", "ch_prereq", by="operator", at=_T0, transaction=tx)
    with chunk_unit(hub_store_connections(engine), keys=[DEPENDENCIES_LOCK]) as tx:
        chunks.dependencies.release("ch_dependent", "ch_prereq", by="operator", at=_at(1), transaction=tx)

    delete.delete(prerequisite, by=person("operator"))

    assert chunks.record.get("ch_prereq") is None


def test_reingest_after_delete_a_withdrawn_hub_ref_degrades_to_an_error_entry(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    created = hub.client.post("/api/work-sources/hub/items", json={"title": "t", "body": "b"}).json()
    ref, chunk_id = created["ref"], created["chunk_id"]
    assert hub.client.delete(f"/api/work-sources/hub/items/{ref}").status_code == 200  # withdraws + deletes
    assert hub.client.get(f"/api/chunks/{chunk_id}").status_code == 404

    reingested = hub.client.post("/api/chunks", json={"tokens": [f"hub:{ref}"]})
    assert reingested.status_code == 201, reingested.text
    new_chunk_id = reingested.json()["chunk_id"]

    entries = hub.client.get(f"/api/chunks/{new_chunk_id}/work-items").json()["items"]
    assert len(entries) == 1
    assert entries[0]["error"] is not None
    assert ref in entries[0]["error"]
