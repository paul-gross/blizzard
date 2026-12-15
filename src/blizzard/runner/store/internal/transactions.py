"""Runner units of work, their opaque tokens, and validated adapter participation."""

from __future__ import annotations

from collections.abc import Generator, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass
from typing import cast

from sqlalchemy import Connection

from blizzard.foundation.store.unit_errors import TransactionMisuse
from blizzard.foundation.store.units import UnitState, accounted, graduate
from blizzard.runner.store.schema import leases as leases_table
from blizzard.runner.store.scoped import RunnerStoreConnections
from blizzard.runner.transactions import (
    IHostLocks,
    IHostTransactions,
    IRunnerOfflineUnits,
    IRunnerReadUnits,
    IRunnerTransactions,
    IRunnerUnits,
    LockedRunnerTransaction,
    RunnerLockKey,
    RunnerReadTransaction,
    RunnerTransaction,
    runner_lock,
)

#: The area whose tables this module writes, matched against each table's ``info["owner"]``.
AREA = "locks"


class _Unit:
    """A runner write unit: the shared kernel's state, scoped by the connections that opened it, and its lock
    coverage."""

    def __init__(self, state: UnitState, *, covers_all: bool = False) -> None:
        self.state = state
        self.covers_all = covers_all
        self.keys: frozenset[RunnerLockKey] = frozenset()
        self.leases: frozenset[str] = frozenset()

    @property
    def store(self) -> RunnerStoreConnections:
        return cast(RunnerStoreConnections, self.state.scope)

    def covers_key(self, key: RunnerLockKey) -> bool:
        return self.covers_all or key in self.keys

    def covers_lease(self, lease_id: str) -> bool:
        return self.covers_all or lease_id in self.leases


class _Transaction:
    def __init__(self, unit: _Unit, locks: IHostLocks) -> None:
        self.unit = unit
        self._locks = locks

    def lock_set(self, *, keys: Sequence[RunnerLockKey] = (), leases: Sequence[str] = ()) -> LockedRunnerTransaction:
        unit = self.unit

        def admit() -> None:
            if leases and unit.store.runner_id is None:
                raise TransactionMisuse("a lease lock needs an opener bound to the lease's runner")

        def acquire(conn: Connection) -> None:
            self._locks.lock_keys(conn, keys)
            lock_leases(conn, unit.store, leases)
            unit.keys = frozenset(keys)
            unit.leases = frozenset(leases)

        graduate(unit.state, acquire, admit=admit)
        return _LockedTransaction(unit, self._locks)


class _LockedTransaction(_Transaction):
    @property
    def locked(self) -> bool:
        return True


@dataclass
class _ReadUnit:
    store: RunnerStoreConnections
    conn: Connection
    active: bool = True


@dataclass(frozen=True)
class _ReadTransaction:
    unit: _ReadUnit


def lock_leases(conn: Connection, store: RunnerStoreConnections, lease_ids: Sequence[str]) -> None:
    """A no-op update of each lease row, in sorted order, confined to the runner ``store`` is bound to. Raises
    :class:`TransactionMisuse` when a lease is not that runner's or does not exist, so no unit holds less than it
    declared."""
    for lease_id in sorted(set(lease_ids)):
        locked = conn.execute(
            store.update(leases_table)
            .where(leases_table.c.lease_id == lease_id)
            .values(lease_id=leases_table.c.lease_id)
        )
        if locked.rowcount == 0:
            raise TransactionMisuse(f"no lease {lease_id} of this runner to lock")


@contextmanager
def _read_unit(store: RunnerStoreConnections) -> Generator[RunnerReadTransaction, None, None]:
    with store.read_transaction() as conn:
        unit = _ReadUnit(store, conn)
        try:
            yield _ReadTransaction(unit)
        finally:
            unit.active = False


class RunnerTransactions:
    """Open write and read-only units over one set of connections: the host's unbound ones, or a runner's."""

    def __init__(self, store: RunnerStoreConnections, locks: IHostLocks) -> None:
        self._store = store
        self._locks = locks

    @contextmanager
    def begin(self) -> Generator[RunnerTransaction, None, None]:
        with self._store.begin() as conn, accounted(conn, self._store) as state:
            yield _Transaction(_Unit(state), self._locks)

    def read(self) -> AbstractContextManager[RunnerReadTransaction]:
        return _read_unit(self._store)


class RunnerBoundTransactions(RunnerTransactions):
    """One runner's opener, over its bound connections: the runner whose key its decisions declare."""

    @property
    def runner_id(self) -> str:
        return self._store.bound_runner_id()


class RunnerOfflineUnits:
    """Open the units of a stopped host's store: each write unit is graduated from birth, takes no lock and writes no
    lock row."""

    def __init__(self, store: RunnerStoreConnections, locks: IHostLocks) -> None:
        self._store = store
        self._locks = locks

    @contextmanager
    def begin(self) -> Generator[LockedRunnerTransaction, None, None]:
        with self._store.begin() as conn, accounted(conn, self._store) as state:
            state.graduated = True
            yield _LockedTransaction(_Unit(state, covers_all=True), self._locks)

    def read(self) -> AbstractContextManager[RunnerReadTransaction]:
        return _read_unit(self._store)


def connection_for(
    store: RunnerStoreConnections,
    transaction: RunnerTransaction,
    *,
    lease: str | None = None,
    key: RunnerLockKey | None = None,
) -> Connection:
    """The unit's connection for a write: only for a token of this database, within its lifetime, covering what is
    asked."""
    if not isinstance(transaction, _Transaction):
        raise TransactionMisuse("transaction is not a write unit of the runner store")
    unit = transaction.unit
    if not unit.state.active or not store.same_database(unit.store):
        raise TransactionMisuse("transaction is inactive or belongs to another database")
    if unit.state.graduated and not isinstance(transaction, _LockedTransaction):
        raise TransactionMisuse("the unlocked token was superseded by graduation")
    if lease is not None and not unit.covers_lease(lease):
        raise TransactionMisuse("transaction does not lock this lease")
    if key is not None and not unit.covers_key(key):
        raise TransactionMisuse("transaction does not lock this key")
    return unit.state.conn


def connection_for_runner(store: RunnerStoreConnections, transaction: RunnerTransaction) -> Connection:
    """The unit's connection for a decision about the runner ``store`` is bound to: only a unit locking that runner's
    key."""
    return connection_for(store, transaction, key=runner_lock(store.bound_runner_id()))


def _read_connection(store: RunnerStoreConnections, transaction: _ReadTransaction, *, write: bool) -> Connection:
    """A read-only unit's connection, for a read of its own database while it is open."""
    unit = transaction.unit
    if write:
        raise TransactionMisuse("a read-only unit refuses a write")
    if not unit.active or not store.same_database(unit.store):
        raise TransactionMisuse("transaction is inactive or belongs to another database")
    return unit.conn


def connection_in(
    store: RunnerStoreConnections,
    transaction: RunnerReadTransaction | None,
    operation: str,
    *,
    write: bool = False,
) -> AbstractContextManager[Connection]:
    """The connection an operation runs on: the caller's unit when it passes one — a read-only unit only for a read —
    else a fresh write transaction (``write``) or read connection that closes with the operation."""
    if isinstance(transaction, _ReadTransaction):
        return nullcontext(_read_connection(store, transaction, write=write))
    if transaction is not None:
        if not isinstance(transaction, _Transaction):
            raise TransactionMisuse("transaction was not created by the runner store")
        return nullcontext(connection_for(store, transaction))
    return store.begin(operation) if write else store.reading(operation)


def read_in(
    store: RunnerStoreConnections, transaction: RunnerReadTransaction | None, operation: str
) -> AbstractContextManager[Connection]:
    """The connection a read runs on: the caller's unit when it passes one, else one fresh read transaction, so every
    statement of the read sees the store as of one moment."""
    if transaction is None:
        return store.read_transaction()
    return connection_in(store, transaction, operation)


def lease_write_in(
    store: RunnerStoreConnections, transaction: RunnerTransaction | None, lease_id: str, operation: str
) -> AbstractContextManager[Connection]:
    """The connection a write to ``lease_id`` runs on: the caller's unit, which must lock that lease, else a fresh
    write transaction that commits with the operation."""
    if transaction is None:
        return store.begin(operation)
    return nullcontext(connection_for(store, transaction, lease=lease_id))


_transactions_conform: type[IRunnerTransactions] = RunnerTransactions
_host_transactions_conform: type[IHostTransactions] = RunnerTransactions
_read_units_conform: type[IRunnerReadUnits] = RunnerTransactions
_offline_units_conform: type[IRunnerOfflineUnits] = RunnerOfflineUnits
_runner_units_conform: type[IRunnerUnits] = RunnerBoundTransactions
