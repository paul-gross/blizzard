"""Host-local decision locks, including resources with no row yet."""

from collections.abc import Sequence

from sqlalchemy import Connection, select
from sqlalchemy.exc import IntegrityError

from winter_fleet.runner.store.schema import store_locks
from winter_fleet.runner.transactions import RunnerLockKey

#: The area whose tables this module writes, matched against each table's ``info["owner"]``.
AREA = "locks"


class HostLockStore:
    """Acquire locks for the rest of the caller's transaction."""

    def lock_keys(self, conn: object, keys: Sequence[RunnerLockKey]) -> None:
        if not isinstance(conn, Connection):
            raise TypeError("runner locks require a store connection")
        for resource in sorted(set(keys)):
            namespace, key = resource.namespace.value, resource.key
            named = (store_locks.c.namespace == namespace) & (store_locks.c.key == key)
            if conn.execute(select(store_locks.c.key).where(named)).first() is None:
                try:
                    with conn.begin_nested():
                        conn.execute(store_locks.insert().values(namespace=namespace, key=key))
                except IntegrityError:
                    # A concurrent creator won. Only the savepoint rolled back.
                    pass
            conn.execute(store_locks.update().where(named).values(key=key))
