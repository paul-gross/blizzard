"""The dialect-neutral mechanics of a write unit: its misuse errors, statement accounting, and one-shot graduation.

A store's unit of work wraps a :class:`UnitState` opened by :func:`accounted` and declares its locks once through
:func:`graduate`; the lock vocabulary, the scope comparison, and the opener stay with the store."""

from collections.abc import Callable, Generator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import Connection, Select, event
from sqlalchemy.exc import IntegrityError


class TransactionMisuse(RuntimeError):
    """A transaction was used outside its lifetime or without the required authority."""


class GraduationError(TransactionMisuse):
    """A transaction cannot acquire locks after a statement or a prior graduation."""


class UnitState:
    """One open unit: its connection, the store scope that opened it, and its graduation bookkeeping."""

    def __init__(self, conn: Connection, scope: object) -> None:
        self.conn = conn
        self.scope = scope
        self.active = True
        self.statements = False
        self.graduated = False

    def account(self, *args: Any, **kwargs: Any) -> None:
        """The `before_cursor_execute` listener: a statement ran in the unit."""
        self.statements = True


@contextmanager
def accounted(conn: Connection, scope: object) -> Generator[UnitState, None, None]:
    """Track statements on ``conn`` for the block; mark the unit inactive on exit, however it exits."""
    unit = UnitState(conn, scope)
    event.listen(conn, "before_cursor_execute", unit.account)
    try:
        yield unit
    finally:
        unit.active = False
        event.remove(conn, "before_cursor_execute", unit.account)


def graduate(
    unit: UnitState,
    acquire: Callable[[Connection], None],
    *,
    admit: Callable[[], None] | None = None,
) -> None:
    """Raise :class:`TransactionMisuse` when ``unit`` is inactive, :class:`GraduationError` after a statement or a prior
    graduation; else run ``admit`` — the store's own refusal of the declaration, which leaves the unit ungraduated —
    then mark it graduated and run ``acquire``, which takes the locks in the caller's declared order."""
    if not unit.active:
        raise TransactionMisuse("transaction is no longer active")
    if unit.statements or unit.graduated:
        raise GraduationError("locks must be declared once before repository statements")
    if admit is not None:
        admit()
    unit.graduated = True
    acquire(unit.conn)


def create_in_unit(
    conn: Connection, insert: Callable[[Connection], None], *, holder: Select[Any], taken: Exception
) -> None:
    """A create inside the caller's unit: a savepoint holds ``insert``, so a concurrent create that took the record's
    name first raises ``taken`` — when ``holder`` finds the row holding it — and the unit can still be read in."""
    try:
        with conn.begin_nested():
            insert(conn)
    except IntegrityError as exc:
        if conn.execute(holder).first() is not None:
            raise taken from exc
        raise
