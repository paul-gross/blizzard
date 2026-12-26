"""Judge expiry only after acquiring the name's lock."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

from winter_fleet.foundation.clock import IClock
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions, LockedTransaction
from winter_fleet.hub.domain.leases.model import Held, INamedLeaseRepository, INamedLeases, Lost, NamedLease, lease_lock


class NamedLeases(INamedLeases):
    def __init__(self, leases: INamedLeaseRepository, transactions: IHubTransactions, clock: IClock) -> None:
        self._leases = leases
        self._transactions = transactions
        self._clock = clock

    def take(self, name: str, holder: str, ttl: timedelta, *, transaction: LockedTransaction) -> Held | None:
        previous = self._leases.get(name, transaction=transaction)
        now = self._clock.now()
        if previous is not None and previous.live(now):
            return None
        version = 1 if previous is None else previous.version + 1
        expiry = now + ttl
        self._leases.save(NamedLease(name, holder, version, expiry), transaction=transaction)
        return Held(version, expiry)

    def renew(self, name: str, version: int, ttl: timedelta) -> datetime | Lost:
        with self._transactions.begin() as unit:
            locked = unit.lock_set(keys=[lease_lock(name)])
            lease = self._leases.get(name, transaction=locked)
            now = self._clock.now()
            if lease is None or lease.version != version or not lease.live(now):
                return Lost()
            expiry = now + ttl
            self._leases.save(replace(lease, expires_at=expiry), transaction=locked)
            return expiry

    def release(self, name: str, version: int, *, transaction: LockedTransaction) -> None:
        if self.holds(name, version, transaction=transaction):
            self._leases.save(NamedLease(name, None, version, None), transaction=transaction)

    def holds(self, name: str, version: int, *, transaction: LockedTransaction) -> bool:
        lease = self._leases.get(name, transaction=transaction)
        return lease is not None and lease.version == version and lease.live(self._clock.now())
