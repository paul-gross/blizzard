"""A runner write unit holds the SQLite writer lock from its ``BEGIN`` (``engineering:sqlite-writer-lock-first``): two
read-then-write units on one WAL file commit in turn without ``SQLITE_BUSY``, and an open read transaction does not
hold a write unit back."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from tests.support.runner_fakes import make_store
from winter_fleet.runner.store.scoped import RunnerStoreConnections

# Long enough that two deferred units would both read before either writes.
_HOLD = 0.3


def _connections_with_counter(tmp_path: Path) -> RunnerStoreConnections:
    connections = make_store(f"sqlite:///{tmp_path / 'runner.db'}").connections
    with connections.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE counter (n INTEGER NOT NULL)")
        conn.exec_driver_sql("INSERT INTO counter (n) VALUES (0)")
    return connections


def _count(connections: RunnerStoreConnections) -> int:
    with connections.read_transaction() as conn:
        return int(conn.exec_driver_sql("SELECT n FROM counter").scalar_one())


def test_two_read_then_write_units_commit_in_turn_without_busy(tmp_path: Path) -> None:
    connections = _connections_with_counter(tmp_path)
    errors: list[BaseException] = []
    start = threading.Barrier(2)

    def increment() -> None:
        try:
            start.wait()
            with connections.begin() as conn:
                n = conn.exec_driver_sql("SELECT n FROM counter").scalar_one()
                time.sleep(_HOLD)
                conn.exec_driver_sql("UPDATE counter SET n = ?", (n + 1,))
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=increment) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert _count(connections) == 2


def test_an_open_read_transaction_does_not_delay_a_write_unit(tmp_path: Path) -> None:
    connections = _connections_with_counter(tmp_path)
    reading = threading.Event()
    written = threading.Event()
    seen: list[int] = []

    def hold_a_read() -> None:
        with connections.read_transaction() as conn:
            seen.append(int(conn.exec_driver_sql("SELECT n FROM counter").scalar_one()))
            reading.set()
            written.wait(timeout=10)
            seen.append(int(conn.exec_driver_sql("SELECT n FROM counter").scalar_one()))

    reader = threading.Thread(target=hold_a_read)
    reader.start()
    assert reading.wait(timeout=10)
    started = time.monotonic()
    with connections.begin() as conn:
        conn.exec_driver_sql("UPDATE counter SET n = 7")
    elapsed = time.monotonic() - started
    written.set()
    reader.join()

    assert elapsed < 1.0
    assert seen == [0, 0]
    assert _count(connections) == 7


def test_a_raising_unit_rolls_back(tmp_path: Path) -> None:
    connections = _connections_with_counter(tmp_path)

    with pytest.raises(RuntimeError), connections.begin() as conn:
        conn.exec_driver_sql("UPDATE counter SET n = 9")
        raise RuntimeError

    assert _count(connections) == 0
