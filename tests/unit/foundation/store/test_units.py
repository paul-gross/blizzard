"""The shared unit kernel refuses a declaration in precedence order and leaves a refused declaration retryable."""

from __future__ import annotations

from collections.abc import Generator

import pytest
from sqlalchemy import Connection, create_engine, text

from winter_fleet.foundation.store.units import GraduationError, TransactionMisuse, accounted, graduate


@pytest.fixture
def conn() -> Generator[Connection, None, None]:
    with create_engine("sqlite://").connect() as connection:
        yield connection


def _refuse() -> None:
    raise TransactionMisuse("refused")


def test_graduate_acquires_once(conn: Connection) -> None:
    acquired: list[Connection] = []
    with accounted(conn, object()) as unit:
        graduate(unit, acquired.append)
        with pytest.raises(GraduationError):
            graduate(unit, acquired.append)
    assert acquired == [conn]


def test_statement_precedes_graduation(conn: Connection) -> None:
    with accounted(conn, object()) as unit:
        conn.execute(text("SELECT 1"))
        with pytest.raises(GraduationError):
            graduate(unit, lambda _: None, admit=_refuse)


def test_inactive_unit_refuses_before_admission(conn: Connection) -> None:
    with accounted(conn, object()) as unit:
        pass
    with pytest.raises(TransactionMisuse) as raised:
        graduate(unit, lambda _: None, admit=_refuse)
    assert not isinstance(raised.value, GraduationError)
    assert str(raised.value) == "transaction is no longer active"


def test_refused_admission_leaves_the_unit_ungraduated(conn: Connection) -> None:
    with accounted(conn, object()) as unit:
        with pytest.raises(TransactionMisuse, match="refused"):
            graduate(unit, lambda _: pytest.fail("acquired"), admit=_refuse)
        assert not unit.graduated
        graduate(unit, lambda _: None)
        assert unit.graduated


def test_listener_stops_counting_after_the_block(conn: Connection) -> None:
    with accounted(conn, object()) as unit:
        pass
    conn.execute(text("SELECT 1"))
    assert not unit.statements
