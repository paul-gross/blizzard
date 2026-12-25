"""The act repository seam — a tenant's acts, appended by the change each one names and never changed after."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.accountability.model import Act
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction


@domain_model
@dataclass(frozen=True)
class ActPage:
    """One page of acts, newest first; ``next_cursor`` is ``None`` exactly when this page is the last one."""

    acts: Sequence[Act]
    next_cursor: str | None


class IReadActRepository(Protocol):
    """Read-only access to acts."""

    def chunk_acts(self, chunk_id: str, *, cursor: str | None, limit: int) -> ActPage:
        """The chunk's acts, newest first, after the act ``cursor`` names. A cursor naming no act of the chunk raises
        :class:`~winter_fleet.hub.domain.kernel.pagination.MalformedCursor`."""
        ...


class IWriteActRepository(IReadActRepository, Protocol):
    """Read-write access to acts."""

    def record(self, act: Act, *, transaction: LockedTransaction) -> None:
        """Append ``act`` in ``transaction``, the unit that writes the change it names."""
        ...
