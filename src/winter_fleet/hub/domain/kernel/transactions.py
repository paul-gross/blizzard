"""Opaque tenant-scoped units of work and their one-shot lock declaration."""

from collections.abc import Sequence
from contextlib import AbstractContextManager
from typing import Protocol

from winter_fleet.foundation.store.unit_errors import GraduationError, TransactionMisuse
from winter_fleet.hub.domain.kernel.locks import HubLock, LockKey, LockNamespace

__all__ = [
    "GraduationError",
    "IHubReadUnits",
    "IHubTransactions",
    "LockedTransaction",
    "ReadTransaction",
    "Transaction",
    "TransactionMisuse",
]


class ReadTransaction(Protocol):
    """An open unit a read joins through ``transaction=``, opaque to its callers: either a read-only unit
    (:class:`IHubReadUnits`) or a write unit (:class:`Transaction`). A read method types its ``transaction=`` as this,
    so it takes either; a write method types it :class:`Transaction`, so a read-only unit never reaches it."""


class Transaction(ReadTransaction, Protocol):
    """An open write unit, opaque to domain callers.

    Graduation: a unit declares the resources it locks exactly once — through one ``lock_*``
    call, made before any repository statement runs in it — and receives a
    :class:`LockedTransaction`. A second declaration, or one after a statement, raises
    :class:`GraduationError`; a token used after its unit closes raises
    :class:`TransactionMisuse`. Repositories refuse a chunk or key the unit does not lock.
    """

    def lock_chunks(self, chunk_ids: Sequence[str]) -> "LockedTransaction": ...

    def lock_keys(self, namespace: LockNamespace, keys: Sequence[str]) -> "LockedTransaction": ...

    def lock_set(
        self,
        *,
        chunks: Sequence[str] = (),
        keys: Sequence[LockKey] = (),
        hub: Sequence[HubLock] = (),
    ) -> "LockedTransaction":
        """Declare the unit's locks, taken in order: chunks, then keys, then ``hub``. A tenant unit may name only
        ``TENANT_LIFECYCLE`` in ``hub``."""
        ...


class LockedTransaction(Transaction, Protocol):
    """A graduated unit; store adapters must additionally check resource coverage.

    It still carries the ``lock_*`` methods of :class:`Transaction`, but a graduated unit cannot
    lock again: every one raises :class:`GraduationError`."""

    @property
    def locked(self) -> bool: ...


class IHubTransactions(Protocol):
    """Opens tenant-scoped units of work."""

    def begin(self) -> AbstractContextManager[Transaction]:
        """Open one write unit that commits when the block exits cleanly and rolls back otherwise."""
        ...


class IHubReadUnits(Protocol):
    """Opens tenant-scoped read-only units: no locks, no writes, and nothing else."""

    def read(self) -> AbstractContextManager[ReadTransaction]:
        """Open one read-only unit over one connection: every read joining it sees the store as of one moment, and a
        write through it is refused. It rolls back when the block exits."""
        ...
