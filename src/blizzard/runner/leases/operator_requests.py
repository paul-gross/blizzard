"""The operator-request repository seams — pending requeues and lease attachments.

The claim and dormant steps read these facts and the operator services write them; the
seams live with the lease concept so both sides name them without an upward edge."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol

from blizzard.runner.leases.chunk_hold import ITakeoverUnit
from blizzard.runner.transactions import LockedRunnerTransaction, RunnerReadTransaction

__all__ = [
    "IReadAttachmentRepository",
    "IReadRequeueRepository",
    "IWriteAttachmentRepository",
    "IWriteRequeueRepository",
]


class IReadRequeueRepository(Protocol):
    """Read-only requeue queries."""

    def pending_requeue_chunk_ids(self) -> set[str]:
        """Every chunk id carrying a requeue mark not yet consumed by a later lease mint.

        The mark is consumed by the next lease mint for the chunk, which is appended after
        the requeue."""
        ...


class IWriteRequeueRepository(IReadRequeueRepository, Protocol):
    """Read-write requeue store — held only by the domain."""

    def record_requeue(self, *, chunk_id: str, at: datetime, unit: ITakeoverUnit) -> None:
        """Append the clearing fact for a chunk's local needs_human hold.

        Written on ``unit``'s transaction, durable once it commits (``bzh:crash-exemptions-runner``), and read back
        by :meth:`pending_requeue_chunk_ids`. It judges nothing: ``blizzard.runner.operator.requeue`` does."""
        ...


class IReadAttachmentRepository(Protocol):
    """Read-only attachment queries."""

    def attachments_for_lease(
        self, lease_id: str, *, transaction: RunnerReadTransaction | None = None
    ) -> dict[str, str]:
        """The lease's explicit artifact submissions, newest content per ``name``.
        Append-only, latest-wins-per-``(lease_id, name)``: a re-attach of
        the same name reads back as the replacement, never a duplicate. Given a ``transaction``, read on it."""
        ...

    def attachment_names_for_lease(self, lease_id: str) -> set[str]:
        """Just the names attached for ``lease_id`` — the produces-coverage check's own lean
        read: it only ever needs to know WHICH names are attached, never their
        content, so this skips fetching and materializing ``attachments_for_lease``'s values."""
        ...


class IWriteAttachmentRepository(IReadAttachmentRepository, Protocol):
    """Read-write attachment store — held only by the domain."""

    def record_attachment(
        self,
        *,
        lease_id: str,
        chunk_id: str,
        node_id: str,
        epoch: int,
        name: str,
        content: str,
        attached_at: datetime,
        transaction: LockedRunnerTransaction,
    ) -> None:
        """Append a worker's explicit artifact submission for ``name`` on ``transaction``, which locks the lease,
        durable when it commits, so it survives a ``kill -9`` before the completion
        submission reads it. Append-only: a later call for the same ``(lease_id, name)``
        is a correction, read back as the replacement, never merged."""
        ...
