"""The runner-requeue-note repository seam — a person's note left with a runner's own requeue of a needs_human chunk,
recorded under the runner that requeued it. Never a hub requeue: nothing here derives status."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction, ReadTransaction


@domain_model
@dataclass(frozen=True)
class RunnerRequeueNote:
    """One note a runner reported with its own requeue: the runner that requeued, the requeue's instant, the note."""

    runner_id: str
    requeued_at: datetime
    note: str


class IReadChunkRunnerRequeuesRepository(Protocol):
    """Read-only runner-requeue-note access."""

    def runner_requeues_for_chunk(
        self, chunk_id: str, *, transaction: ReadTransaction | None = None
    ) -> list[RunnerRequeueNote]:
        """The chunk's runner requeue notes, oldest first — read in ``transaction`` when given."""
        ...


class IWriteChunkRunnerRequeuesRepository(IReadChunkRunnerRequeuesRepository, Protocol):
    """Read-write runner-requeue-note access."""

    def record_runner_requeue(
        self,
        chunk_id: str,
        *,
        runner_id: str,
        note: str,
        requeued_at: datetime,
        at: datetime,
        transaction: LockedTransaction,
    ) -> None:
        """Append one runner requeue note, landed at ``at``, in ``transaction``, a unit that locks the chunk."""
        ...
