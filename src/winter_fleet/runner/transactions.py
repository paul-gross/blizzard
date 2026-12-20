"""Runner decision locks in acquisition order, and the opaque units of work that declare them."""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from winter_fleet.foundation.host_record_kind import RecordKind
from winter_fleet.foundation.roles import domain_model


class RunnerLock(StrEnum):
    """Declaration order is acquisition rank."""

    HOSTING = "hosting"
    HOST_SETTINGS = "host_settings"
    HOST_RECORDS = "host_records"
    RUNNER = "runner"


_RANK = {namespace: rank for rank, namespace in enumerate(RunnerLock)}


@domain_model
@dataclass(frozen=True)
class RunnerLockKey:
    """One resource, with an empty key for a host-wide singleton."""

    namespace: RunnerLock
    key: str

    def __lt__(self, other: RunnerLockKey) -> bool:
        return (_RANK[self.namespace], self.key) < (_RANK[other.namespace], other.key)


def hosting_lock() -> RunnerLockKey:
    return RunnerLockKey(RunnerLock.HOSTING, "")


def host_settings_lock() -> RunnerLockKey:
    return RunnerLockKey(RunnerLock.HOST_SETTINGS, "")


def host_records_lock(kind: RecordKind) -> RunnerLockKey:
    return RunnerLockKey(RunnerLock.HOST_RECORDS, kind.value)


def runner_lock(runner_id: str) -> RunnerLockKey:
    return RunnerLockKey(RunnerLock.RUNNER, runner_id)


class IRunnerLockOwner(Protocol):
    """The runner a runner scope's units serve: a decision about it declares ``runner_lock(runner_id)``."""

    @property
    def runner_id(self) -> str: ...


class IHostLocks(Protocol):
    """The host member used by store openers on their own connection."""

    def lock_keys(self, conn: object, keys: Sequence[RunnerLockKey]) -> None: ...


class RunnerReadTransaction(Protocol):
    """An open unit a read joins through ``transaction=``, opaque to its callers: a read-only unit or a write unit. A
    write method types its ``transaction=`` as :class:`RunnerTransaction`, so a read-only unit never reaches it."""


class RunnerTransaction(RunnerReadTransaction, Protocol):
    """An open write unit, opaque to the domain: it declares its locks once, before any statement, or raises
    ``GraduationError``; a token used after its unit closes raises ``TransactionMisuse``."""

    def lock_set(self, *, keys: Sequence[RunnerLockKey] = (), leases: Sequence[str] = ()) -> LockedRunnerTransaction:
        """Declare the unit's locks, taken in order: ``keys`` by rank then key, then ``leases`` sorted."""
        ...


class LockedRunnerTransaction(RunnerTransaction, Protocol):
    """A graduated unit; a store checks that it covers the resource written."""

    @property
    def locked(self) -> bool: ...


class IRunnerTransactions(Protocol):
    """Opens write units over the host's database."""

    def begin(self) -> AbstractContextManager[RunnerTransaction]:
        """One write unit that commits when the block exits cleanly and rolls back otherwise."""
        ...


class IRunnerUnits(IRunnerTransactions, IRunnerLockOwner, Protocol):
    """One runner's opener: its write units, and the runner whose key a decision on them declares."""


class IHostTransactions(IRunnerTransactions, Protocol):
    """Opens write units over the host's database on its host-scoped connections, for writes that span runners."""


class IRunnerReadUnits(Protocol):
    """Opens read-only units."""

    def read(self) -> AbstractContextManager[RunnerReadTransaction]:
        """One read-only unit: every read joining it sees the store as of one moment, a write through it is refused,
        and it rolls back when the block exits."""
        ...


class IRunnerOfflineUnits(IRunnerReadUnits, Protocol):
    """Opens the units of a stopped host's store, which no other writer reaches."""

    def begin(self) -> AbstractContextManager[LockedRunnerTransaction]:
        """One write unit that takes no lock and covers every key and lease."""
        ...
