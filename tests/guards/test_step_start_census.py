"""Every store write that releases a route or moves a chunk off its node ends the visit's ``step_starts`` row itself:
the census (``tests/support/step_start_census.py``) finds each one under ``src/winter_fleet`` and fails one that leaves
a live row behind."""

from __future__ import annotations

import ast
from textwrap import dedent

import pytest

from tests.support.step_start_census import ALLOWED, census, unended, writes_of

#: Every write that ends a visit today.
_WRITES = {
    "hub/store/internal/chunk_delivery_store.py:ChunkDeliveryStore.finalize_delivery",
    "hub/store/internal/chunk_hub_exec_store.py:ChunkHubExecStore._transition_conn",
    "hub/store/internal/chunk_lifecycle_store.py:ChunkLifecycleStore.record_stop",
    "hub/store/internal/chunk_lifecycle_store.py:ChunkLifecycleStore.record_completion",
    "hub/store/internal/chunk_movement_store.py:ChunkMovementStore._record_transition_conn",
    "hub/store/internal/chunk_movement_store.py:ChunkMovementStore._record_migration_conn",
    "hub/store/internal/chunk_movement_store.py:ChunkMovementStore.record_restart",
    "hub/store/internal/chunk_movement_store.py:ChunkMovementStore._repin_by_restart",
    "hub/store/internal/chunk_route_store.py:ChunkRouteStore.record_route_released",
    "hub/store/internal/chunk_rows.py:record_deleted_row",
    "hub/store/internal/chunk_rows.py:record_grouped_row_conn",
}


def test_every_write_that_ends_a_visit_ends_its_row() -> None:
    writes = census()

    assert {w.where for w in writes} == _WRITES
    assert unended(writes) == []


def test_every_allowance_names_a_write_the_census_finds() -> None:
    assert set(ALLOWED) <= {w.where for w in census()}


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            """
            class Store:
                def release(self, conn, chunk_id, at):
                    conn.execute(self._store.insert(s.route_released).values(chunk_id=chunk_id, released_at=at))
            """,
            id="route-release",
        ),
        pytest.param(
            """
            def move(conn, chunk_id):
                conn.execute(statements_of(conn).insert(s.transitions).values(chunk_id=chunk_id))
            """,
            id="transition",
        ),
        pytest.param(
            """
            def stop(conn):
                conn.execute(text("INSERT INTO chunk_stopped (chunk_id) VALUES (:c)"))
            """,
            id="sql-text",
        ),
        pytest.param(
            """
            def restart(conn, rows):
                conn.execute(stmts.insert_rows(s.chunk_restarts, rows))
            """,
            id="insert-rows",
        ),
    ],
)
def test_a_write_that_leaves_a_live_row_behind_fails(source: str) -> None:
    writes = writes_of(ast.parse(dedent(source)), "hub/store/internal/example.py")

    assert len(writes) == 1
    assert unended(writes) == [writes[0].where]


def test_a_write_that_ends_its_row_passes() -> None:
    source = """
        def release(conn, chunk_id, at):
            conn.execute(statements_of(conn).insert(s.route_released).values(chunk_id=chunk_id))
            end_visit(conn, chunk_id, at=at)
        """

    writes = writes_of(ast.parse(dedent(source)), "hub/store/internal/example.py")

    assert unended(writes) == []


def test_an_end_in_a_nested_function_does_not_count() -> None:
    source = """
        def release(conn, chunk_id, at):
            conn.execute(statements_of(conn).insert(s.route_released).values(chunk_id=chunk_id))
            def later():
                end_visit(conn, chunk_id, at=at)
        """

    writes = writes_of(ast.parse(dedent(source)), "hub/store/internal/example.py")

    assert unended(writes) == ["hub/store/internal/example.py:release"]


def test_a_read_of_a_census_table_is_no_write() -> None:
    source = """
        def read(conn):
            return conn.execute(select(s.route_released)).all()
        """

    assert writes_of(ast.parse(dedent(source)), "hub/store/internal/example.py") == []
