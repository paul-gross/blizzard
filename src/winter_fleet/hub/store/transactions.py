"""Tenant write units, opaque tokens, and validated adapter participation."""

from collections.abc import Generator, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass

from sqlalchemy import Connection

from winter_fleet.foundation.roles import collaborator
from winter_fleet.foundation.store.unit_errors import TransactionMisuse
from winter_fleet.foundation.store.units import UnitState, accounted, graduate
from winter_fleet.hub.domain.kernel.locks import HubLock, LockKey, LockNamespace
from winter_fleet.hub.domain.kernel.transactions import (
    IHubReadUnits,
    IHubTransactions,
    LockedTransaction,
    ReadTransaction,
    Transaction,
)
from winter_fleet.hub.store.errors import HubStoreConnections
from winter_fleet.hub.store.locking import lock_chunk_row, lock_hub, lock_keys
from winter_fleet.hub.store.scoped import ScopedConnections
from winter_fleet.hub.tenancy import StoreScope, TenantId


class _Unit:
    """A hub write unit: the shared kernel's state, scoped by the store that opened it, and its lock coverage."""

    def __init__(self, state: UnitState[ScopedConnections]) -> None:
        self.state = state
        self.chunks: frozenset[str] = frozenset()
        self.keys: frozenset[LockKey] = frozenset()
        self.hub: frozenset[HubLock] = frozenset()

    @property
    def store(self) -> ScopedConnections:
        return self.state.scope

    @property
    def conn(self) -> Connection:
        return self.state.conn


class _Transaction:
    def __init__(self, unit: _Unit) -> None:
        self.unit = unit

    def lock_chunks(self, chunk_ids: Sequence[str]) -> LockedTransaction:
        return self.lock_set(chunks=chunk_ids)

    def lock_keys(self, namespace: LockNamespace, keys: Sequence[str]) -> LockedTransaction:
        return self.lock_set(keys=[LockKey(namespace, key) for key in keys])

    def lock_set(
        self,
        *,
        chunks: Sequence[str] = (),
        keys: Sequence[LockKey] = (),
        hub: Sequence[HubLock] = (),
    ) -> LockedTransaction:
        unit = self.unit

        def admit() -> None:
            if any(lock is not HubLock.TENANT_LIFECYCLE for lock in hub):
                raise TransactionMisuse("a tenant unit may name only the tenant lifecycle lock")

        def acquire(conn: Connection) -> None:
            unit.hub = frozenset(hub)
            unit.chunks = frozenset(chunks)
            unit.keys = frozenset(keys)
            for chunk_id in sorted(unit.chunks):
                lock_chunk_row(conn, chunk_id)
            for lock_key in sorted(unit.keys):
                lock_keys(conn, lock_key.namespace, [lock_key.key])
            for lock in sorted(unit.hub):
                lock_hub(conn, lock)

        graduate(unit.state, acquire, admit=admit)
        return _LockedTransaction(unit)


class _LockedTransaction(_Transaction):
    @property
    def locked(self) -> bool:
        return True


class HubTransactions:
    """Open ordinary scoped writes; the tenant-open guard precedes statement accounting."""

    def __init__(self, store: ScopedConnections) -> None:
        self._store = store

    @contextmanager
    def begin(self) -> Generator[Transaction, None, None]:
        with self._store.write("hub_transaction") as conn, accounted(conn, self._store) as state:
            yield _Transaction(_Unit(state))


@collaborator
@dataclass
class _ReadUnit:
    #: Each scope the unit serves: the store a joining read names it by, and that scope over the unit's one connection.
    scopes: tuple[tuple[ScopedConnections, ScopedConnections], ...]
    active: bool = True

    def serving(self, store: ScopedConnections) -> ScopedConnections | None:
        """``store``'s scope over the unit's connection, while the unit is open and serves it."""
        if not self.active:
            return None
        return next((own for named, own in self.scopes if named.same_store_and_scope(store)), None)


@dataclass(frozen=True)
class _ReadTransaction:
    unit: _ReadUnit


class HubReadUnits:
    """Open tenant read-only units, each over one read transaction of the tenant's scoped connections."""

    def __init__(self, store: ScopedConnections) -> None:
        self._stores = (store,)

    @contextmanager
    def read(self) -> Generator[ReadTransaction, None, None]:
        with self._stores[0].read_transaction("hub_read_unit") as borrowed:
            unit = _ReadUnit(tuple((store, borrowed.scoped(store.scope)) for store in self._stores))
            try:
                yield _ReadTransaction(unit)
            finally:
                unit.active = False


class SharedReadUnits(HubReadUnits):
    """Read units a narrowed scope's reads share with its tenant's, so what is judged over the whole tenant is of the
    same moment as what is shown."""

    def __init__(self, store: ScopedConnections, tenant: ScopedConnections) -> None:
        super().__init__(store)
        self._stores = (store, tenant)


_read_units_conform: type[IHubReadUnits] = HubReadUnits


def connection_for(
    store: ScopedConnections,
    transaction: Transaction,
    *,
    chunk: str | None = None,
    key: LockKey | None = None,
    hub: HubLock | None = None,
) -> Connection:
    """Resolve a token only for its originating store, lifetime, and requested lock coverage."""
    if not isinstance(transaction, _Transaction):
        raise TransactionMisuse("transaction was not created by the hub store")
    unit = transaction.unit
    if not unit.state.active or not unit.store.same_store_and_scope(store):
        raise TransactionMisuse("transaction is inactive or belongs to another store scope")
    if unit.state.graduated and not isinstance(transaction, _LockedTransaction):
        raise TransactionMisuse("the unlocked token was superseded by graduation")
    if chunk is not None and (not isinstance(transaction, _LockedTransaction) or chunk not in unit.chunks):
        raise TransactionMisuse("transaction does not lock this chunk")
    if key is not None and (not isinstance(transaction, _LockedTransaction) or key not in unit.keys):
        raise TransactionMisuse("transaction does not lock this key")
    if hub is not None and (not isinstance(transaction, _LockedTransaction) or hub not in unit.hub):
        raise TransactionMisuse("transaction does not lock this hub lock")
    return unit.conn


def _read_connection(
    store: ScopedConnections, transaction: _ReadTransaction, operation: str, *, write: bool
) -> AbstractContextManager[Connection]:
    """A read-only unit's connection bound to ``store``'s scope, for a read of a scope it serves while it is open."""
    if write:
        raise TransactionMisuse("a read-only unit refuses a write")
    borrowed = transaction.unit.serving(store)
    if borrowed is None:
        raise TransactionMisuse("transaction is inactive or belongs to another store scope")
    return borrowed.read(operation)


def connection_in(
    store: ScopedConnections, transaction: ReadTransaction | None, operation: str, *, write: bool = False
) -> AbstractContextManager[Connection]:
    """The connection an operation runs on: the caller's unit when it passes one — a read-only unit only for a read
    — else a fresh scoped ``read`` (or ``write``) that closes with the operation."""
    if isinstance(transaction, _ReadTransaction):
        return _read_connection(store, transaction, operation, write=write)
    if transaction is not None:
        if not isinstance(transaction, _Transaction):
            raise TransactionMisuse("transaction was not created by the hub store")
        return nullcontext(connection_for(store, transaction))
    return store.write(operation) if write else store.read(operation)


_transactions_conform: type[IHubTransactions] = HubTransactions


def tenant_transactions(connections: ScopedConnections) -> HubTransactions:
    """A tenant's ordinary unit-of-work opener over ``connections`` — the opener a closing or closed tenant, which has
    no container scope, is served by."""
    return HubTransactions(connections)


class ClosedTenantUnits:
    """Opens a tenant's ordinary unit of work for a tenant with no container scope — one closing or closed, which the
    domain renames or tears down — over the hub's borrowed connections."""

    def __init__(self, connections: HubStoreConnections) -> None:
        self._connections = connections

    def __call__(self, tenant: TenantId) -> HubTransactions:
        return tenant_transactions(self._connections.scoped(StoreScope(tenant)))
