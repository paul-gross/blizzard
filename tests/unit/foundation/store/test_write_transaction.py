"""``write_transaction`` opens ``BEGIN IMMEDIATE`` on SQLite and the engine's default elsewhere; it commits on a clean
exit and rolls back on raise."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from winter_fleet.foundation.store.write_transaction import write_transaction


def _engine(dialect: str) -> tuple[MagicMock, MagicMock]:
    engine = MagicMock()
    engine.dialect.name = dialect
    return engine, engine.connect.return_value.__enter__.return_value


def test_a_sqlite_unit_begins_immediate_and_commits() -> None:
    engine, conn = _engine("sqlite")
    with write_transaction(engine):
        pass
    conn.exec_driver_sql.assert_called_once_with("BEGIN IMMEDIATE")
    conn.commit.assert_called_once_with()
    conn.rollback.assert_not_called()


def test_a_postgres_unit_issues_no_begin_and_keeps_the_default_isolation() -> None:
    engine, conn = _engine("postgresql")
    with write_transaction(engine):
        pass
    conn.exec_driver_sql.assert_not_called()
    conn.execution_options.assert_not_called()
    conn.commit.assert_called_once_with()


def test_a_raising_unit_rolls_back_and_does_not_commit() -> None:
    engine, conn = _engine("sqlite")
    with pytest.raises(RuntimeError), write_transaction(engine):
        raise RuntimeError
    conn.rollback.assert_called_once_with()
    conn.commit.assert_not_called()
