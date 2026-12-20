"""``ChunkDependenciesStore`` — the declared dependency edge's round-trip and release
(component tier). Migrated-to-head sqlite-on-disk, the
``tests/component/hub/store/internal/test_chunk_delivery_store.py`` shape."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import pytest
from sqlalchemy import Engine, func

from tests.support.chunk_units import chunk_unit
from tests.support.scaffolding import chunk_stores, hub_store_connections, migrate_to, seed_chunk, seed_graph
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.hub.domain.chunk.ports.dependencies import (
    DEPENDENCIES_LOCK,
    FoldMint,
    FoldTarget,
    IWriteChunkDependenciesRepository,
)
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.errors import HubStoreError
from winter_fleet.hub.store.scoped import ScopedConnections

_NOW = datetime(2026, 9, 2, 12, 0, 0, tzinfo=UTC)


def _dependencies(tmp_path: Path) -> tuple[IWriteChunkDependenciesRepository, ScopedConnections, Engine]:
    _, engine = migrate_to(tmp_path, "head")
    with engine.begin() as conn:
        seed_graph(conn, "gr_1", at=_NOW)
        seed_chunk(conn, "ch_dependent", graph_id="gr_1", at=_NOW)
        seed_chunk(conn, "ch_prereq", graph_id="gr_1", at=_NOW)
    connections = hub_store_connections(engine)
    return chunk_stores(engine, FixedClock(instant=_NOW)).dependencies, connections, engine


def test_declared_edge_round_trips_through_the_seam(tmp_path: Path) -> None:
    dependencies, connections, _ = _dependencies(tmp_path)

    with chunk_unit(connections, ["ch_dependent", "ch_prereq"], keys=[DEPENDENCIES_LOCK]) as tx:
        declared = dependencies.declare("ch_dependent", "ch_prereq", by="user:alice", at=_NOW, transaction=tx)

    assert declared.dependent_chunk_id == "ch_dependent"
    assert declared.prerequisite_chunk_id == "ch_prereq"
    assert declared.declared_by == "user:alice"
    assert declared.declared_at == _NOW
    assert declared.released_at is None
    assert declared.released_by is None
    assert declared.standing is True

    fetched = dependencies.standing_edge("ch_dependent", "ch_prereq")
    assert fetched == declared
    assert dependencies.list_standing_edges() == [declared]


def test_released_edge_reads_released_and_still_exists(tmp_path: Path) -> None:
    dependencies, connections, engine = _dependencies(tmp_path)
    with chunk_unit(connections, ["ch_dependent", "ch_prereq"], keys=[DEPENDENCIES_LOCK]) as tx:
        declared = dependencies.declare("ch_dependent", "ch_prereq", by="user:alice", at=_NOW, transaction=tx)
    released_at = _NOW + timedelta(hours=1)

    with chunk_unit(connections, [], keys=[DEPENDENCIES_LOCK]) as tx:
        released = dependencies.release("ch_dependent", "ch_prereq", by="user:bob", at=released_at, transaction=tx)

    assert released is not None
    assert released.dependency_id == declared.dependency_id
    assert released.released_at == released_at
    assert released.released_by == "user:bob"
    assert released.standing is False

    # No longer standing — absent from both standing reads.
    assert dependencies.standing_edge("ch_dependent", "ch_prereq") is None
    assert dependencies.list_standing_edges() == []

    # The row is never deleted — it still exists, released.
    with engine.connect() as conn:
        count = conn.execute(
            hub_store_connections(engine)
            .select(s.chunk_dependencies, func.count())
            .where(s.chunk_dependencies.c.dependency_id == declared.dependency_id)
        ).scalar()
    assert count == 1


def test_release_is_a_no_op_when_no_edge_stands(tmp_path: Path) -> None:
    dependencies, connections, _ = _dependencies(tmp_path)

    with chunk_unit(connections, [], keys=[DEPENDENCIES_LOCK]) as tx:
        assert dependencies.release("ch_dependent", "ch_prereq", by="user:bob", at=_NOW, transaction=tx) is None


def test_declare_after_release_mints_a_fresh_row(tmp_path: Path) -> None:
    dependencies, connections, _ = _dependencies(tmp_path)
    with chunk_unit(connections, ["ch_dependent", "ch_prereq"], keys=[DEPENDENCIES_LOCK]) as tx:
        first = dependencies.declare("ch_dependent", "ch_prereq", by="user:alice", at=_NOW, transaction=tx)
    with chunk_unit(connections, [], keys=[DEPENDENCIES_LOCK]) as tx:
        dependencies.release("ch_dependent", "ch_prereq", by="user:alice", at=_NOW + timedelta(hours=1), transaction=tx)

    with chunk_unit(connections, ["ch_dependent", "ch_prereq"], keys=[DEPENDENCIES_LOCK]) as tx:
        second = dependencies.declare(
            "ch_dependent", "ch_prereq", by="user:alice", at=_NOW + timedelta(hours=2), transaction=tx
        )

    assert second.dependency_id != first.dependency_id
    assert dependencies.standing_edge("ch_dependent", "ch_prereq") == second


def test_list_standing_edges_orders_by_declared_at_ascending(tmp_path: Path) -> None:
    """``derive_blocked_markings``'s "earliest-declared wins" rule
    delegates entirely to this ordering, so it must be pinned here — declared with
    genuinely different ``declared_at`` instants, and out of chronological call order, so
    a store that returned insertion order rather than sorting would fail this."""
    dependencies, connections, engine = _dependencies(tmp_path)
    with engine.begin() as conn:
        seed_chunk(conn, "ch_prereq_2", graph_id="gr_1", at=_NOW)

    with chunk_unit(connections, ["ch_dependent", "ch_prereq", "ch_prereq_2"], keys=[DEPENDENCIES_LOCK]) as tx:
        later = dependencies.declare(
            "ch_dependent", "ch_prereq_2", by="user:alice", at=_NOW + timedelta(hours=1), transaction=tx
        )
        earlier = dependencies.declare("ch_dependent", "ch_prereq", by="user:alice", at=_NOW, transaction=tx)

    ordered = dependencies.list_standing_edges()

    assert [e.dependency_id for e in ordered] == [earlier.dependency_id, later.dependency_id]


def test_standing_edges_for_names_a_chunk_in_either_role(tmp_path: Path) -> None:
    """``standing_edges_for`` — the one-hop-each-way bounded read: every
    standing edge naming the chunk as dependent or as prerequisite, in one list."""
    dependencies, connections, engine = _dependencies(tmp_path)
    with engine.begin() as conn:
        seed_chunk(conn, "ch_dependent_2", graph_id="gr_1", at=_NOW)
    with chunk_unit(connections, ["ch_dependent", "ch_dependent_2", "ch_prereq"], keys=[DEPENDENCIES_LOCK]) as tx:
        as_dependent = dependencies.declare("ch_dependent", "ch_prereq", by="user:alice", at=_NOW, transaction=tx)
        as_prerequisite = dependencies.declare(
            "ch_dependent_2",
            "ch_dependent",
            by="user:alice",
            at=_NOW + timedelta(hours=1),
            transaction=tx,
        )

    edges = dependencies.standing_edges_for("ch_dependent")

    assert [e.dependency_id for e in edges] == [as_dependent.dependency_id, as_prerequisite.dependency_id]


def test_standing_edges_for_excludes_edges_naming_other_chunks(tmp_path: Path) -> None:
    dependencies, connections, engine = _dependencies(tmp_path)
    with engine.begin() as conn:
        seed_chunk(conn, "ch_other", graph_id="gr_1", at=_NOW)
    with chunk_unit(connections, ["ch_other", "ch_prereq"], keys=[DEPENDENCIES_LOCK]) as tx:
        dependencies.declare("ch_other", "ch_prereq", by="user:alice", at=_NOW, transaction=tx)

    assert dependencies.standing_edges_for("ch_dependent") == []


def test_standing_edges_for_excludes_a_released_edge(tmp_path: Path) -> None:
    dependencies, connections, _ = _dependencies(tmp_path)
    with chunk_unit(connections, ["ch_dependent", "ch_prereq"], keys=[DEPENDENCIES_LOCK]) as tx:
        dependencies.declare("ch_dependent", "ch_prereq", by="user:alice", at=_NOW, transaction=tx)
    with chunk_unit(connections, [], keys=[DEPENDENCIES_LOCK]) as tx:
        dependencies.release("ch_dependent", "ch_prereq", by="user:alice", at=_NOW + timedelta(hours=1), transaction=tx)

    assert dependencies.standing_edges_for("ch_dependent") == []


def test_record_fold_releases_mints_and_records_grouped_atomically(tmp_path: Path) -> None:
    """``ChunkDependenciesStore.record_fold`` — the fold's own composite write:
    a chunk's own ``chunk_grouped`` row, one release, and one mint, all in one
    transaction. The minted pair never revives the released row's ``dependency_id``."""
    dependencies, connections, engine = _dependencies(tmp_path)
    with engine.begin() as conn:
        seed_chunk(conn, "ch_survivor", graph_id="gr_1", at=_NOW)
    with chunk_unit(connections, ["ch_dependent", "ch_prereq"], keys=[DEPENDENCIES_LOCK]) as tx:
        declared = dependencies.declare("ch_dependent", "ch_prereq", by="user:alice", at=_NOW, transaction=tx)
    at = _NOW + timedelta(hours=1)

    with chunk_unit(connections, ["ch_dependent", "ch_prereq", "ch_survivor"], keys=[DEPENDENCIES_LOCK]) as tx:
        grouped_ids = dependencies.record_fold(
            [
                FoldTarget(
                    chunk_id="ch_prereq",
                    release=[declared.dependency_id],
                    mint=[FoldMint("ch_dependent", "ch_survivor", _NOW)],
                )
            ],
            grouped_into="ch_survivor",
            by="fold",
            at=at,
            transaction=tx,
        )

    assert grouped_ids["ch_prereq"] > 0
    assert dependencies.standing_edge("ch_dependent", "ch_prereq") is None
    minted = dependencies.standing_edge("ch_dependent", "ch_survivor")
    assert minted is not None
    assert minted.dependency_id != declared.dependency_id
    assert minted.declared_by == "fold"
    assert minted.declared_at == _NOW  # the carried instant, not the fold's own
    with engine.connect() as conn:
        released = (
            conn.execute(
                hub_store_connections(engine)
                .select(s.chunk_dependencies)
                .where(s.chunk_dependencies.c.dependency_id == declared.dependency_id)
            )
            .mappings()
            .one()
        )
    assert released["released_at"] == at

    with engine.connect() as conn:
        grouped = hub_store_connections(engine).select(s.chunk_grouped)
        row = conn.execute(grouped.where(s.chunk_grouped.c.chunk_id == "ch_prereq")).mappings().one()
    assert row["grouped_into"] == "ch_survivor"


def test_record_fold_writes_every_target_in_one_transaction(tmp_path: Path) -> None:
    """A fault partway through a later target's write rolls back an earlier target's row
    too — proven against the real engine, since a cross-target rollback
    is not observable through a seam double."""
    dependencies, connections, engine = _dependencies(tmp_path)
    with engine.begin() as conn:
        seed_chunk(conn, "ch_survivor", graph_id="gr_1", at=_NOW)
        seed_chunk(conn, "ch_a", graph_id="gr_1", at=_NOW)
        seed_chunk(conn, "ch_b", graph_id="gr_1", at=_NOW)
    at = _NOW + timedelta(hours=1)

    with (
        pytest.raises(HubStoreError),
        chunk_unit(connections, ["ch_a", "ch_b", "ch_survivor"], keys=[DEPENDENCIES_LOCK]) as tx,
    ):
        dependencies.record_fold(
            [
                FoldTarget(chunk_id="ch_a", release=[], mint=[]),
                # A `None` dependent id fails the NOT NULL column only after ch_a's row
                # lands on the same connection — covers both targets' writes, not one.
                FoldTarget(chunk_id="ch_b", release=[], mint=[FoldMint(cast(str, None), "ch_survivor", _NOW)]),
            ],
            grouped_into="ch_survivor",
            by="fold",
            at=at,
            transaction=tx,
        )

    with engine.connect() as conn:
        assert conn.execute(hub_store_connections(engine).select(s.chunk_grouped)).all() == []


def test_list_standing_edges_breaks_a_declared_at_tie_by_dependency_id(tmp_path: Path) -> None:
    """The same rule's tiebreak (``bzh:sql-portable`` — an explicit total order, never an
    implicit one): two edges declared at the identical instant still resolve to one
    deterministic order, ascending by the minted ``dependency_id``."""
    dependencies, connections, engine = _dependencies(tmp_path)
    with engine.begin() as conn:
        seed_chunk(conn, "ch_prereq_2", graph_id="gr_1", at=_NOW)

    with chunk_unit(connections, ["ch_dependent", "ch_prereq", "ch_prereq_2"], keys=[DEPENDENCIES_LOCK]) as tx:
        first = dependencies.declare("ch_dependent", "ch_prereq", by="user:alice", at=_NOW, transaction=tx)
        second = dependencies.declare("ch_dependent", "ch_prereq_2", by="user:alice", at=_NOW, transaction=tx)

    ordered = dependencies.list_standing_edges()

    assert [e.dependency_id for e in ordered] == sorted([first.dependency_id, second.dependency_id])
