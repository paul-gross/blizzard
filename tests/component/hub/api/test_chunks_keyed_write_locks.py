"""Check-then-act decisions without a chunk row to lock are serialized (component tier).

Ingest, the default-graph mint, and promote each read their guard on the connection they
write on, under a lock (``bzh:store-exclusive-write``). The interleavings pause the first
writer inside its locked transaction, following ``tests/component/hub/api/test_stop_claim_race.py``. Tests run
on SQLite, whose one writer lock serializes every writer — per-key non-serialization is
asserted structurally, on the lock rows written."""

from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from tests.support.acts import person
from tests.support.packaged_graphs import packaged_default_yaml
from tests.support.scaffolding import (
    HubHarness,
    build_hub,
    default_tenant,
    hub_scoped,
    ingest,
    pointer_token,
    with_test_lock_wait,
)
from winter_fleet.hub.domain.chunk.model import Chunk
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.graph.authoring import DefaultGraphService, GraphMintService
from winter_fleet.hub.domain.graph.lifecycle import GraphLifecycleService
from winter_fleet.hub.domain.graph.model import Graph
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction, Transaction
from winter_fleet.hub.domain.operations.promote import ChunkNotPromotable, PromoteService
from winter_fleet.hub.graphs import PACKAGED as PACKAGED_GRAPHS
from winter_fleet.hub.store import schema as s


def _live_chunks_holding(hub: HubHarness, source: str, ref: str) -> list[str]:
    return [
        c.chunk_id
        for c in hub.default_adapter(IReadChunkRecordRepository).list_all()
        if any(w.ref == ref for w in c.work_refs)
    ]


def test_two_overlapping_ingests_of_one_pointer_mint_once(tmp_path: Path) -> None:
    """Pause the first ingest inside its locked transaction, after its guard read, and prove an
    overlapping ingest of the same pointer waits, then loses with the held-pointer 409."""
    hub = build_hub(tmp_path)
    with_test_lock_wait(hub)
    entered = threading.Event()
    release = threading.Event()
    record: Any = hub.default_adapter(IReadChunkRecordRepository)
    real_mint = record.mint

    def _blocking_mint(chunk: Chunk, *, transaction: LockedTransaction) -> None:
        entered.set()
        assert release.wait(timeout=60), "test never released the first ingest"
        return real_mint(chunk, transaction=transaction)

    record.mint = _blocking_mint
    body = {"tokens": [pointer_token({"source": "default", "ref": "1"})]}
    results: dict[str, Any] = {}
    errors: dict[str, BaseException] = {}

    def _ingest(name: str) -> None:
        try:
            results[name] = hub.client.post("/api/chunks", json=body)
        except BaseException as error:
            errors[name] = error

    first = threading.Thread(target=_ingest, args=("first",))
    first.start()
    assert entered.wait(timeout=60), "first ingest never reached its locked mint"
    second = threading.Thread(target=_ingest, args=("second",))
    second.start()
    second.join(timeout=0.3)
    assert second.is_alive(), "the second ingest completed while the first held the pointer lock"

    release.set()
    first.join(timeout=60)
    second.join(timeout=60)
    record.mint = real_mint
    assert not first.is_alive() and not second.is_alive(), "an ingest never finished after the first was released"
    for name, error in errors.items():
        raise AssertionError(f"the {name} ingest raised") from error

    assert results["first"].status_code == 201, results["first"].text
    assert results["second"].status_code == 409, results["second"].text
    assert results["first"].json()["chunk_id"] in results["second"].text
    assert _live_chunks_holding(hub, "default", "1") == [results["first"].json()["chunk_id"]]


def test_ingests_of_different_pointers_lock_only_their_own_keys(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    ingest(hub, [{"source": "default", "ref": "1"}], promote=False)
    ingest(hub, [{"source": "default", "ref": "2"}, {"source": "hub", "ref": "1"}], promote=False)

    with hub.engine.connect() as conn:
        rows = conn.execute(
            hub_scoped(
                sa.select(s.keyed_locks.c.namespace, s.keyed_locks.c.key).where(s.keyed_locks.c.namespace == "work_ref")
            )
        ).all()
    assert sorted(row.key for row in rows) == sorted(
        json.dumps(pair) for pair in (["default", "1"], ["default", "2"], ["hub", "1"])
    )


def test_two_concurrent_first_default_graph_resolutions_mint_it_once(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    with_test_lock_wait(hub)
    graph_store: Any = hub.default_adapter(GraphMintService).graphs
    entered = threading.Event()
    release = threading.Event()
    real_mint = graph_store.mint

    def _blocking_mint(
        graph: Graph, *, definition_yaml: str, at: datetime, transaction: Transaction | None = None
    ) -> None:
        entered.set()
        assert release.wait(timeout=60), "test never released the first mint"
        return real_mint(graph, definition_yaml=definition_yaml, at=at, transaction=transaction)

    graph_store.mint = _blocking_mint
    ids: dict[str, str] = {}
    errors: dict[str, BaseException] = {}

    def _ensure(name: str) -> None:
        try:
            graph = hub.default_adapter(DefaultGraphService).ensure_default(
                PACKAGED_GRAPHS.default.doc, definition_yaml=packaged_default_yaml()
            )
            ids[name] = graph.graph_id
        except BaseException as error:
            errors[name] = error

    first = threading.Thread(target=_ensure, args=("first",))
    first.start()
    assert entered.wait(timeout=60), "first resolution never reached its locked mint"
    second = threading.Thread(target=_ensure, args=("second",))
    second.start()
    second.join(timeout=0.3)
    assert second.is_alive(), "the second resolution completed while the first held the name lock"

    release.set()
    first.join(timeout=60)
    second.join(timeout=60)
    graph_store.mint = real_mint
    assert not first.is_alive() and not second.is_alive(), "a resolution never finished after the first was released"
    for name, error in errors.items():
        raise AssertionError(f"the {name} resolution raised") from error

    assert ids["first"] == ids["second"]
    with hub.engine.connect() as conn:
        minted = conn.execute(
            hub_scoped(sa.select(s.graphs.c.graph_id).where(s.graphs.c.name == PACKAGED_GRAPHS.default.doc.name))
        ).all()
    assert [row.graph_id for row in minted] == [ids["first"]]


def test_an_enable_landing_after_the_default_graph_read_is_honoured_by_the_locked_reread(tmp_path: Path) -> None:
    """The default name's only mint is retired, so ``ensure_default``'s unlocked read finds no enabled graph; an
    operator's enable lands before its locked unit opens. The locked re-read sees it and returns that graph rather
    than minting a second."""
    hub = build_hub(tmp_path)
    doc = PACKAGED_GRAPHS.default.doc
    service = hub.default_adapter(DefaultGraphService)
    first = service.ensure_default(doc, definition_yaml=packaged_default_yaml())
    lifecycle = hub.resolve(default_tenant(hub.engine), GraphLifecycleService)
    lifecycle.retire(first, by="operator")
    store: Any = hub.default_adapter(GraphMintService).graphs
    real = store.get_enabled_by_name

    def _enabling_after_the_read(name: str, *, transaction: Transaction | None = None) -> Graph | None:
        answer = real(name, transaction=transaction)
        if transaction is None:
            store.get_enabled_by_name = real
            lifecycle.enable(first, by="operator")
        return answer

    store.get_enabled_by_name = _enabling_after_the_read

    resolved = service.ensure_default(doc, definition_yaml=packaged_default_yaml())

    assert resolved.graph_id == first.graph_id
    with hub.engine.connect() as conn:
        minted = conn.execute(hub_scoped(sa.select(s.graphs.c.graph_id).where(s.graphs.c.name == doc.name))).all()
    assert [row.graph_id for row in minted] == [first.graph_id]


def test_a_chunk_stopped_after_its_caller_resolved_it_is_not_promoted(tmp_path: Path) -> None:
    """Stop the chunk after the caller resolved it, before the promote's unit opens, and prove
    promotability is judged from the facts read in that unit, not from the entity it was handed."""
    hub = build_hub(tmp_path)
    chunk_id = ingest(hub, [{"source": "default", "ref": "1"}], promote=False)
    chunk = hub.default_adapter(IReadChunkRecordRepository).get(chunk_id)
    assert chunk is not None
    stopped = hub.client.post(f"/api/chunks/{chunk_id}/stop", json={"by": "operator"})
    assert stopped.status_code == 202, stopped.text

    with pytest.raises(ChunkNotPromotable):
        hub.default_adapter(PromoteService).promote(chunk, by=person())

    with hub.engine.connect() as conn:
        assert (
            conn.execute(hub_scoped(sa.select(s.chunk_promoted).where(s.chunk_promoted.c.chunk_id == chunk_id))).first()
            is None
        )
