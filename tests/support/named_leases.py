"""Exercise the same simultaneous take on both stores."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier

from winter_fleet.foundation.clock import FixedClock
from winter_fleet.hub.domain.leases.model import Held, lease_lock
from winter_fleet.hub.domain.leases.service import NamedLeases
from winter_fleet.hub.store.internal.named_lease_store import NamedLeaseStore
from winter_fleet.hub.store.scoped import ScopedConnections
from winter_fleet.hub.store.transactions import HubTransactions


def race_takes(store: ScopedConnections, name: str) -> None:
    clock = FixedClock(datetime(2026, 1, 1, tzinfo=UTC))
    transactions = HubTransactions(store)
    leases = NamedLeases(NamedLeaseStore(store), transactions, clock)
    ready = Barrier(2, timeout=10)
    ttl = timedelta(minutes=1)

    def take(holder: str) -> Held | None:
        ready.wait()
        with transactions.begin() as unit:
            return leases.take(name, holder, ttl, transaction=unit.lock_set(keys=[lease_lock(name)]))

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(take, ("first", "second")))
    assert results.count(None) == 1
    assert Held(1, clock.now() + ttl) in results
