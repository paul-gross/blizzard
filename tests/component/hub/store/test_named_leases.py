"""Lease ownership ends at expiry, release, or replacement."""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event

import pytest

from tests.support.scaffolding import hub_store_connections, migrated_hub_at
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.hub.domain.kernel.transactions import TransactionMisuse
from winter_fleet.hub.domain.leases.model import Held, Lost, lease_lock
from winter_fleet.hub.domain.leases.service import NamedLeases
from winter_fleet.hub.store.internal.named_lease_store import NamedLeaseStore
from winter_fleet.hub.store.scoped import ScopedConnections
from winter_fleet.hub.store.transactions import HubTransactions


@pytest.fixture
def store(tmp_path: Path) -> Iterator[ScopedConnections]:
    url = f"sqlite:///{tmp_path / 'hub.db'}"
    migrated_hub_at(url)
    engine = create_engine_from_url(url)
    try:
        yield hub_store_connections(engine)
    finally:
        engine.dispose()


def test_only_one_take_wins(store: ScopedConnections) -> None:
    clock = FixedClock(datetime(2026, 1, 1, tzinfo=UTC))
    transactions = HubTransactions(store)
    leases = NamedLeases(NamedLeaseStore(store), transactions, clock)
    ttl = timedelta(minutes=1)
    keys = [lease_lock("one")]
    started = Event()

    def contend() -> Held | None:
        started.set()
        with transactions.begin() as unit:
            return leases.take("one", "b", ttl, transaction=unit.lock_set(keys=keys))

    with ThreadPoolExecutor(max_workers=1) as worker:
        with transactions.begin() as unit:
            first = leases.take("one", "a", ttl, transaction=unit.lock_set(keys=keys))
            assert first == Held(1, clock.now() + ttl)
            second = worker.submit(contend)
            assert started.wait(timeout=5)
            assert not second.done()
        assert second.result(timeout=5) is None


def test_expiry_and_stale_versions(store: ScopedConnections) -> None:
    clock = FixedClock(datetime(2026, 1, 1, tzinfo=UTC))
    transactions = HubTransactions(store)
    leases = NamedLeases(NamedLeaseStore(store), transactions, clock)
    ttl = timedelta(minutes=1)
    keys = [lease_lock("role")]
    with transactions.begin() as unit:
        locked = unit.lock_set(keys=keys)
        assert leases.take("role", "a", ttl, transaction=locked) == Held(1, clock.now() + ttl)
    clock.advance(ttl / 2)
    assert leases.renew("role", 1, ttl) == clock.now() + ttl
    clock.advance(ttl)
    with transactions.begin() as unit:
        assert not leases.holds("role", 1, transaction=unit.lock_set(keys=keys))
    assert leases.renew("role", 1, ttl) == Lost()
    with transactions.begin() as unit:
        locked = unit.lock_set(keys=keys)
        assert leases.take("role", "b", ttl, transaction=locked) == Held(2, clock.now() + ttl)
        leases.release("role", 1, transaction=locked)
        assert leases.holds("role", 2, transaction=locked)
    assert leases.renew("role", 1, ttl) == Lost()
    with transactions.begin() as unit:
        locked = unit.lock_set(keys=keys)
        leases.release("role", 2, transaction=locked)
        assert not leases.holds("role", 2, transaction=locked)
        assert leases.take("role", "a", ttl, transaction=locked) == Held(3, clock.now() + ttl)


def test_requires_the_matching_key(store: ScopedConnections) -> None:
    with pytest.raises(TransactionMisuse), HubTransactions(store).begin() as unit:
        NamedLeaseStore(store).get("one", transaction=unit.lock_set(keys=[lease_lock("other")]))
