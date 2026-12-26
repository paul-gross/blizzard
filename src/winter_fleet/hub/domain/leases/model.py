"""A lease keeps its last version even while free, so a former holder cannot act on a later take."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.kernel.locks import LockKey, LockNamespace
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction


def lease_lock(name: str) -> LockKey:
    return LockKey(LockNamespace.NAMED_LEASE, name)


@domain_model
@dataclass(frozen=True)
class Held:
    version: int
    expires_at: datetime


@domain_model
@dataclass(frozen=True)
class Lost:
    """The requested version no longer holds the name."""


class INamedLeases(Protocol):
    """Callers declare lease_lock(name) in their unit. Renewal opens its own unit."""

    def take(self, name: str, holder: str, ttl: timedelta, *, transaction: LockedTransaction) -> Held | None: ...
    def renew(self, name: str, version: int, ttl: timedelta) -> datetime | Lost: ...
    def release(self, name: str, version: int, *, transaction: LockedTransaction) -> None: ...
    def holds(self, name: str, version: int, *, transaction: LockedTransaction) -> bool: ...


@domain_model
@dataclass(frozen=True)
class NamedLease:
    name: str
    holder: str | None
    version: int
    expires_at: datetime | None

    def live(self, now: datetime) -> bool:
        return self.holder is not None and self.expires_at is not None and now < self.expires_at


class INamedLeaseRepository(Protocol):
    def get(self, name: str, *, transaction: LockedTransaction) -> NamedLease | None: ...
    def save(self, lease: NamedLease, *, transaction: LockedTransaction) -> None: ...
