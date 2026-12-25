"""``IReadChunkRouteRepository.live_routes_of_runners`` (component tier).

Proves the plural answers what ``live_routes_of_runner`` answers per runner, drops an unknown runner, excludes a chunk
since re-routed to another runner, issues no statement for no runners, stays correct across a lowered ``BATCH_SIZE``,
and costs a statement count that grows with batches, not runners (`bzh:bulk-reconstitution`)."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine

from tests.support.chunk_stores import ChunkStores
from tests.support.chunk_units import chunk_unit
from tests.support.load_all_facts_seed import T0, seeded_chunk_stores
from tests.support.scaffolding import count_queries, hub_store_connections, seed_chunk_record, seed_promote
from winter_fleet.foundation.store import batching as batching_module
from winter_fleet.hub.domain.chunk.model import Chunk, RouteReleaseCause
from winter_fleet.hub.domain.runners.route import Route


def _route(store: ChunkStores, engine: Engine, chunk_id: str, runner_id: str, *, after: int = 0) -> None:
    """Claim ``chunk_id`` for ``runner_id``, releasing whatever route stood on it first when ``after`` is set."""
    at = T0 + timedelta(seconds=after)
    if after == 0:
        seed_chunk_record(store, Chunk(chunk_id=chunk_id, graph_id="gr_1", work_refs=[], minted_at=T0))
        seed_promote(store, engine, chunk_id, at=T0)
    with chunk_unit(hub_store_connections(engine), [chunk_id]) as tx:
        if after:
            store.route.record_route_released(chunk_id, at=at, cause=RouteReleaseCause.RELEASE, transaction=tx)
            at += timedelta(seconds=1)
        store.route.record_route(
            Route(chunk_id=chunk_id, runner_id=runner_id, workspace_id="w1", environment_ids=["e1"], created_at=at),
            token_hash=f"th_{chunk_id}_{runner_id}_{after}",
            at=at,
            transaction=tx,
            step_node_id=None,
        )


def test_plural_matches_the_singular_per_runner_and_drops_an_unknown_runner(tmp_path: Path) -> None:
    store, engine, _ = seeded_chunk_stores(tmp_path)
    _route(store, engine, "ch_a", "r1")
    _route(store, engine, "ch_b", "r1")
    _route(store, engine, "ch_c", "r2")

    got = store.route.live_routes_of_runners(["r1", "r2", "r_none", "r_unknown"])

    assert set(got) == {"r1", "r2"}
    for runner_id in ("r1", "r2"):
        assert got[runner_id] == store.route.live_routes_of_runner(runner_id)
    assert [r.chunk_id for r in got["r1"]] == ["ch_a", "ch_b"]


def test_a_chunk_re_routed_away_belongs_only_to_its_new_runner(tmp_path: Path) -> None:
    store, engine, _ = seeded_chunk_stores(tmp_path)
    _route(store, engine, "ch_a", "r1")
    _route(store, engine, "ch_a", "r2", after=10)

    got = store.route.live_routes_of_runners(["r1", "r2"])

    assert got.keys() == {"r2"}
    assert [r.chunk_id for r in got["r2"]] == ["ch_a"]


def test_no_runners_issue_no_statement(tmp_path: Path) -> None:
    store, engine, _ = seeded_chunk_stores(tmp_path)

    assert count_queries(engine, lambda: store.route.live_routes_of_runners([])) == 0
    assert store.route.live_routes_of_runners([]) == {}


def test_answer_is_unchanged_and_statements_grow_per_batch_across_a_lowered_batch_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, engine, _ = seeded_chunk_stores(tmp_path)
    runners = [f"r{i}" for i in range(7)]
    for runner_id in runners:
        _route(store, engine, f"ch_{runner_id}", runner_id)
    whole = store.route.live_routes_of_runners(runners)
    whole_count = count_queries(engine, lambda: store.route.live_routes_of_runners(runners))

    monkeypatch.setattr(batching_module, "BATCH_SIZE", 3)

    assert store.route.live_routes_of_runners(runners) == whole
    # 7 runners → 3 candidate batches, and the 7 candidate chunks → 3 route batches of the shared reader.
    assert count_queries(engine, lambda: store.route.live_routes_of_runners(runners)) > whole_count


def test_statement_count_is_equal_at_one_runner_and_many(tmp_path: Path) -> None:
    (tmp_path / "small").mkdir()
    (tmp_path / "large").mkdir()
    small, small_engine, _ = seeded_chunk_stores(tmp_path / "small")
    _route(small, small_engine, "ch_0", "r0")
    large, large_engine, _ = seeded_chunk_stores(tmp_path / "large")
    for i in range(6):
        _route(large, large_engine, f"ch_{i}", f"r{i}")

    one = count_queries(small_engine, lambda: small.route.live_routes_of_runners(["r0"]))
    many = count_queries(large_engine, lambda: large.route.live_routes_of_runners([f"r{i}" for i in range(6)]))

    assert one == many
