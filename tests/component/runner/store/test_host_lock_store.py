"""Runner lock acquisition order and reuse across units."""

from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.exc import OperationalError

from blizzard.foundation.host_record_kind import RecordKind
from blizzard.foundation.store.engine import create_engine_from_url
from blizzard.runner.store.internal.host_lock_store import HostLockStore
from blizzard.runner.transactions import host_records_lock, host_settings_lock, hosting_lock, runner_lock
from tests.support.migrations.store_backends import Backend, RunnerHost
from tests.support.runner_fakes import make_host_stores, make_store


def test_keys_sort_by_namespace_rank_then_key() -> None:
    keys = [
        runner_lock("b"),
        host_records_lock(RecordKind.WORKSPACE),
        host_settings_lock(),
        runner_lock("a"),
        hosting_lock(),
        host_records_lock(RecordKind.SUBSCRIPTION),
    ]
    assert [(resource.namespace.value, resource.key) for resource in sorted(keys)] == [
        ("hosting", ""),
        ("host_settings", ""),
        ("host_records", "subscription"),
        ("host_records", "workspace"),
        ("runner", "a"),
        ("runner", "b"),
    ]


def test_two_units_reuse_one_lock_row(tmp_path: Path) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'host.db'}")
    locks = make_host_stores(store).locks
    try:
        with store.engine.connect() as conn:
            conn.exec_driver_sql("BEGIN IMMEDIATE")
            locks.lock_keys(conn, [runner_lock("r")])
            conn.rollback()
            assert conn.execute(sa.text("SELECT count(*) FROM store_locks")).scalar_one() == 0
        for _ in range(2):
            with store.engine.begin() as conn:
                conn.exec_driver_sql("BEGIN IMMEDIATE")
                locks.lock_keys(conn, [runner_lock("r")])
                assert conn.execute(sa.text("SELECT namespace, key FROM store_locks")).all() == [("runner", "r")]
    finally:
        store.engine.dispose()


def test_losing_first_insert_preserves_the_outer_unit(runner_host: RunnerHost, store_backend: Backend) -> None:
    engine = create_engine_from_url(runner_host().db_url)
    locks = HostLockStore()
    try:
        with engine.begin() as conn:
            if store_backend is Backend.SQLITE:
                conn.exec_driver_sql("BEGIN IMMEDIATE")
            locks.lock_keys(conn, [runner_lock("before")])

            # Put the winner between the absence check and the savepoint. SQLite
            # serializes writers, so stage the same conflict in the outer unit.
            winner_inserted = False

            def win_race(connection: sa.Connection, name: str | None) -> None:
                nonlocal winner_inserted
                insert = sa.text("INSERT INTO store_locks (namespace, key) VALUES ('runner', 'r')")
                if store_backend is Backend.SQLITE:
                    connection.execute(insert)
                else:
                    with engine.begin() as winner:
                        winner.execute(insert)
                winner_inserted = True

            event.listen(conn, "savepoint", win_race, once=True)
            locks.lock_keys(conn, [runner_lock("r")])
            assert winner_inserted
        with engine.connect() as reader:
            assert reader.execute(sa.text("SELECT key FROM store_locks ORDER BY key")).scalars().all() == [
                "before",
                "r",
            ]
    finally:
        engine.dispose()


def test_existing_row_excludes_another_unit_until_commit(runner_host: RunnerHost, store_backend: Backend) -> None:
    if store_backend is not Backend.POSTGRES:
        pytest.skip("SQLite serializes writers at the database level")
    engine = create_engine_from_url(runner_host().db_url)
    locks = HostLockStore()
    keys = [runner_lock("r")]
    try:
        with engine.begin() as seed:
            locks.lock_keys(seed, keys)
        with engine.begin() as holder:
            locks.lock_keys(holder, keys)
            with pytest.raises(OperationalError) as blocked, engine.begin() as contender:
                contender.execute(sa.text("SET LOCAL lock_timeout = '100ms'"))
                locks.lock_keys(contender, keys)
            assert getattr(blocked.value.orig, "sqlstate", None) == "55P03"
        with engine.begin() as successor:
            locks.lock_keys(successor, keys)
    finally:
        engine.dispose()
