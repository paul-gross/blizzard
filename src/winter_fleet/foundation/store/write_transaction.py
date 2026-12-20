"""One write transaction over one connection, holding the SQLite writer lock from its ``BEGIN``.

pysqlite opens a deferred ``BEGIN`` lazily before the first write, so a unit that reads first takes a read snapshot
and only asks for the writer lock at its first write; a second writer that committed meanwhile makes that upgrade fail
with ``SQLITE_BUSY`` at once, past ``busy_timeout``. The opener issues ``BEGIN IMMEDIATE`` on SQLite before the first
statement, so a contending writer waits on ``busy_timeout`` at the ``BEGIN`` instead. Postgres keeps the engine's
default isolation. The unit commits on a clean exit and rolls back on raise."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager

from sqlalchemy import Connection, Engine


@contextmanager
def write_transaction(engine: Engine) -> Generator[Connection, None, None]:
    """A connection of ``engine`` inside one write transaction, committed on a clean exit, rolled back on raise, and
    closed on leaving the ``with``."""
    with engine.connect() as conn:
        if engine.dialect.name == "sqlite":
            conn.exec_driver_sql("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.rollback()
            raise
        conn.commit()
