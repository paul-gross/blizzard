"""One lease per tenant and name, accessed only with the name locked."""

from __future__ import annotations

from winter_fleet.hub.domain.kernel.transactions import LockedTransaction
from winter_fleet.hub.domain.leases.model import INamedLeaseRepository, NamedLease, lease_lock
from winter_fleet.hub.store.schema import named_leases
from winter_fleet.hub.store.scoped import ScopedConnections, statements_of
from winter_fleet.hub.store.transactions import connection_for


class NamedLeaseStore(INamedLeaseRepository):
    def __init__(self, store: ScopedConnections) -> None:
        self._store = store

    def get(self, name: str, *, transaction: LockedTransaction) -> NamedLease | None:
        conn = connection_for(self._store, transaction, key=lease_lock(name))
        row = conn.execute(statements_of(conn).select(named_leases).where(named_leases.c.name == name)).one_or_none()
        return None if row is None else NamedLease(name, row.holder, row.version, row.expires_at)

    def save(self, lease: NamedLease, *, transaction: LockedTransaction) -> None:
        conn = connection_for(self._store, transaction, key=lease_lock(lease.name))
        statements = statements_of(conn)
        values = {"holder": lease.holder, "version": lease.version, "expires_at": lease.expires_at}
        updated = conn.execute(statements.update(named_leases).where(named_leases.c.name == lease.name).values(values))
        if not updated.rowcount:
            conn.execute(statements.insert(named_leases).values(name=lease.name, **values))
