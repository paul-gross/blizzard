"""``ChunkDeliveryStore.count_landed_since`` — the routine-baselines read's own
landings-since count (component tier). Migrated-to-head
sqlite-on-disk, the ``tests/component/hub/store/internal/test_finding_store_sets.py`` shape."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import Engine

from tests.support.chunk_stores import ChunkStores
from tests.support.hub_node_artifacts import record_landing
from tests.support.scaffolding import (
    chunk_stores,
    chunk_unit,
    count_queries,
    default_tenant,
    hub_store_connections,
    migrate_to,
    seed_chunk,
    seed_graph,
)
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.store import batching as batching_module
from winter_fleet.hub.domain.chunk.model import CloseEnqueueDecision
from winter_fleet.hub.store import schema

_NOW = datetime(2026, 7, 16, 12, 0, 0, tzinfo=UTC)
_NO_REFS = CloseEnqueueDecision(closable=frozenset(), skipped=frozenset())


def _seeded(tmp_path: Path) -> Engine:
    _, engine = migrate_to(tmp_path, "head")
    with engine.begin() as conn:
        seed_graph(conn, "gr_1", at=_NOW)
        seed_chunk(conn, "ch_1", graph_id="gr_1", at=_NOW)
        seed_chunk(conn, "ch_2", graph_id="gr_1", at=_NOW)
    return engine


def _stores(tmp_path: Path) -> tuple[Engine, ChunkStores]:
    engine = _seeded(tmp_path)
    return engine, chunk_stores(engine, FixedClock(instant=_NOW))


def _land(engine: Engine, stores: ChunkStores, chunk_id: str, **kwargs: Any) -> None:
    with chunk_unit(hub_store_connections(engine), chunk_id) as unit:
        record_landing(stores.artifacts, chunk_id, close_decision=_NO_REFS, transaction=unit, **kwargs)


def test_a_landing_records_the_repository_record_it_resolved_to(tmp_path: Path) -> None:
    engine, stores = _stores(tmp_path)
    _land(engine, stores, "ch_1", repo="acme/widget", commit_hash="a1", repository_id="repo_widget", at=_NOW)
    _land(engine, stores, "ch_1", repo="acme/gadget", commit_hash="b2", repository_id="repo_gadget", at=_NOW)

    landed = schema.delivery_repo_landed
    with engine.connect() as conn:
        rows = dict(
            conn.execute(
                sa.select(landed.c.repo, landed.c.repository_id).where(landed.c.tenant_id == default_tenant(engine))
            )
            .tuples()
            .all()
        )
    assert rows == {"acme/widget": "repo_widget", "acme/gadget": "repo_gadget"}


def test_count_landed_since_counts_only_rows_strictly_after(tmp_path: Path) -> None:
    engine, stores = _stores(tmp_path)
    delivery = stores.delivery
    before = _NOW - timedelta(hours=1)
    after = _NOW + timedelta(hours=1)
    _land(engine, stores, "ch_1", repo="blizzard", commit_hash="a1", at=before)
    _land(engine, stores, "ch_2", repo="blizzard", commit_hash="b2", at=after)

    assert delivery.count_landed_since("blizzard", _NOW) == 1


def test_count_landed_since_ignores_a_different_repo(tmp_path: Path) -> None:
    engine, stores = _stores(tmp_path)
    delivery = stores.delivery
    _land(engine, stores, "ch_1", repo="other-repo", commit_hash="a1", at=_NOW + timedelta(hours=1))

    assert delivery.count_landed_since("blizzard", _NOW) == 0


def test_count_landed_since_is_zero_with_no_landings(tmp_path: Path) -> None:
    delivery = _stores(tmp_path)[1].delivery

    assert delivery.count_landed_since("blizzard", _NOW) == 0


def _landed_world(tmp_path: Path) -> tuple[Engine, ChunkStores]:
    engine, stores = _stores(tmp_path)
    _land(engine, stores, "ch_1", repo="blizzard", commit_hash="a1", at=_NOW - timedelta(hours=1))
    _land(engine, stores, "ch_2", repo="blizzard", commit_hash="b2", at=_NOW + timedelta(hours=1))
    _land(engine, stores, "ch_1", repo="web", commit_hash="c3", at=_NOW + timedelta(hours=2))
    return engine, stores


def _pairs() -> list[tuple[str, datetime]]:
    return [
        ("blizzard", _NOW),
        ("blizzard", _NOW - timedelta(hours=2)),
        ("web", _NOW),
        ("web", _NOW + timedelta(hours=3)),
        ("never-landed", _NOW),
    ]


def test_count_landed_since_for_answers_each_pair_as_the_singular_does(tmp_path: Path) -> None:
    _, stores = _landed_world(tmp_path)
    delivery = stores.delivery

    counts = delivery.count_landed_since_for(_pairs())

    assert counts == {pair: delivery.count_landed_since(*pair) for pair in _pairs()}
    assert counts[("blizzard", _NOW)] == 1
    assert counts[("blizzard", _NOW - timedelta(hours=2))] == 2


def test_count_landed_since_for_gives_one_repo_a_distinct_count_per_since(tmp_path: Path) -> None:
    _, stores = _landed_world(tmp_path)

    counts = stores.delivery.count_landed_since_for([("blizzard", _NOW), ("blizzard", _NOW - timedelta(hours=2))])

    assert sorted(counts.values()) == [1, 2]


def test_count_landed_since_for_is_zero_with_no_landings(tmp_path: Path) -> None:
    delivery = _stores(tmp_path)[1].delivery

    assert delivery.count_landed_since_for([("blizzard", _NOW)]) == {("blizzard", _NOW): 0}


def test_count_landed_since_for_issues_no_statement_for_no_pairs(tmp_path: Path) -> None:
    engine, stores = _stores(tmp_path)

    assert stores.delivery.count_landed_since_for([]) == {}
    assert count_queries(engine, lambda: stores.delivery.count_landed_since_for([])) == 0


def test_count_landed_since_for_statements_are_flat_across_pair_count(tmp_path: Path) -> None:
    engine, stores = _landed_world(tmp_path)
    delivery = stores.delivery

    one = count_queries(engine, lambda: delivery.count_landed_since_for(_pairs()[:1]))
    many = count_queries(engine, lambda: delivery.count_landed_since_for(_pairs()))

    assert one == many


def test_count_landed_since_for_stays_correct_across_a_lowered_batch_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, stores = _landed_world(tmp_path)
    delivery = stores.delivery
    whole = delivery.count_landed_since_for(_pairs())
    whole_count = count_queries(engine, lambda: delivery.count_landed_since_for(_pairs()))

    monkeypatch.setattr(batching_module, "BATCH_SIZE", 2)

    assert delivery.count_landed_since_for(_pairs()) == whole
    assert count_queries(engine, lambda: delivery.count_landed_since_for(_pairs())) == 3 * whole_count


def test_landing_history_pages_in_write_order_not_repo_or_timestamp(tmp_path: Path) -> None:
    engine, stores = _stores(tmp_path)
    delivery = stores.delivery
    for chunk, repo, at in [("ch_1", "z", _NOW), ("ch_2", "other", _NOW), ("ch_1", "a", _NOW - timedelta(days=1))]:
        _land(engine, stores, chunk, repo=repo, commit_hash=repo + "-sha", at=at)
    first = delivery.landing_facts("ch_1", after=0, limit=1)
    second = delivery.landing_facts("ch_1", after=first[0].sequence, limit=1)
    assert [(f.repo, f.commit_hash, f.landed_at) for f in first + second] == [
        ("z", "z-sha", _NOW),
        ("a", "a-sha", _NOW - timedelta(days=1)),
    ]
    assert second[0].sequence > first[0].sequence
    assert delivery.landing_facts("ch_1", after=second[0].sequence, limit=1) == []
