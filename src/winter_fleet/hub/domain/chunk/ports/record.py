"""The chunk-record repository seam — the chunk row itself: mint and its
mutable configuration columns."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.chunk.model import Chunk, IntendedMigration
from winter_fleet.hub.domain.chunk.ports.queue import QueueList
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction, ReadTransaction, Transaction
from winter_fleet.hub.domain.projects.model import ProjectId
from winter_fleet.hub.domain.urgency.model import UrgencyId


@domain_model
@dataclass(frozen=True)
class ChunkPage:
    """A bounded, keyset-paginated page of :meth:`IReadChunkRecordRepository.list_page`
    — ``next_cursor`` is ``None`` exactly when this page is the last one."""

    chunks: list[Chunk]
    next_cursor: str | None


@domain_model
@dataclass(frozen=True)
class QueueKey:
    """What ranking a queue or backlog member reads of its chunk — :meth:`IReadChunkRecordRepository.queue_keys`."""

    chunk_id: str
    project_id: ProjectId | None
    minted_at: datetime


class IReadChunkRecordRepository(Protocol):
    """Read-only chunk-record access."""

    def exists(self, chunk_id: str) -> bool:
        """Whether a non-ephemeral chunk exists, without loading its record."""
        ...

    def get(self, chunk_id: str, *, transaction: ReadTransaction | None = None) -> Chunk | None: ...
    def get_many(self, chunk_ids: Sequence[str], *, transaction: ReadTransaction | None = None) -> dict[str, Chunk]:
        """`get`'s batched sibling — every requested id's chunk, keyed by chunk id. An id
        that doesn't exist or is ephemeral is silently dropped, the same as `get`
        returning None for it. Joins ``transaction`` when one is given."""
        ...

    def graph_id_of_many(self, chunk_ids: Sequence[str]) -> dict[str, str]:
        """Every requested id's graph pin, keyed by chunk id, ephemeral ids excluded —
        `get_many`'s narrower sibling for a caller that only needs the graph pin."""
        ...

    def projects_of(self, chunk_ids: Collection[str]) -> dict[str, ProjectId]:
        """The project of each requested chunk, keyed by chunk id — a grouped-away or deleted chunk's included, since
        what is announced of one still belongs to its project. A chunk of no project is absent."""
        ...

    def list_ready(self, *, statuses: Mapping[str, ChunkStatus], transaction: Transaction | None = None) -> list[Chunk]:
        """The ready queue's own candidate set, bucketed by ``statuses`` — the caller's
        own already-derived live fleet statuses (``load_live_statuses()``), trusted as given
        with no re-verification against a fresh facts read; a caller passing a stale map
        can see a chunk bucketed by a status it has since moved past. Joins ``transaction``
        when one is given — a caller deciding on the list derives ``statuses`` in that unit too."""
        ...

    def list_not_ready(
        self, *, statuses: Mapping[str, ChunkStatus], transaction: Transaction | None = None
    ) -> list[Chunk]:
        """The backlog's own candidate set (``bzh:ranking-is-per-list``). See
        `list_ready` for ``statuses`` and ``transaction``."""
        ...

    def queue_keys(self, list_: QueueList, *, statuses: Mapping[str, ChunkStatus]) -> list[QueueKey]:
        """The ranking keys of ``list_``'s members, in no particular order — the members :meth:`list_ready` /
        :meth:`list_not_ready` names, without reconstituting a chunk. See `list_ready` for ``statuses``."""
        ...

    def list_all(self) -> list[Chunk]: ...
    def pinned_to_actionless_hub_nodes(self) -> list[str]:
        """The ids of every live chunk pinned to a graph holding a hub node that names no action, in one
        read — candidates only: whether a chunk stands at that node is the caller's to confirm."""
        ...

    def newest_done(self, *, limit: int, project: ProjectId | None = None) -> list[str]:
        """The ids of the ``limit`` most recently finished ``done`` chunks, newest first —
        :meth:`ChunkFacts.completed_at` order, ``chunk_id`` breaking a same-instant tie.
        ``project`` narrows the ranking to that project's chunks."""
        ...

    def list_page(
        self,
        *,
        cursor: str | None = None,
        limit: int,
        done_since: datetime | None = None,
        done_kept: Collection[str] = (),
        project: ProjectId | None = None,
    ) -> ChunkPage:
        """``list_all``'s bounded sibling: newest-minted first, ``chunk_id`` breaking a
        same-instant tie. ``cursor`` is a prior
        :attr:`ChunkPage.next_cursor`; any other raises
        :class:`~winter_fleet.hub.domain.kernel.pagination.MalformedCursor`. ``done_since`` drops chunks settled
        ``done`` before it — sound, not exact: a tie stays in — except the ids in ``done_kept``, which it never drops.
        ``project`` narrows the walk to that project's chunks, in the same order; a cursor from a
        walk under one ``project`` continues only that walk."""
        ...


class IWriteChunkRecordRepository(IReadChunkRecordRepository, Protocol):
    """Read-write chunk-record access."""

    def record_deleted(self, chunk_id: str, *, by: str, at: datetime, transaction: LockedTransaction) -> int: ...

    def set_environments_wanted(
        self, chunk_id: str, *, environments_wanted: int, transaction: LockedTransaction
    ) -> None:
        """Overwrite environments_wanted under the chunk row lock."""
        ...

    def set_urgency(self, chunk_id: str, *, urgency_id: UrgencyId, transaction: LockedTransaction) -> None:
        """Overwrite a chunk's urgency in place, in ``transaction``, which locks the chunk's row and the
        urgency's key; its rank and every other column untouched."""
        ...

    def mint(self, chunk: Chunk, *, transaction: LockedTransaction) -> None:
        """Insert a freshly minted chunk's rows in ``transaction``, which locks every one of the chunk's pointer keys
        (:func:`~winter_fleet.hub.domain.chunk.ports.work_refs.work_ref_lock`)."""
        ...

    def set_graph(self, chunk_id: str, *, graph_id: str, transaction: LockedTransaction) -> None:
        """Repin a not-ready or ready-unclaimed chunk to a different workflow graph, in ``transaction``, which
        locks the chunk's row.

        A plain column overwrite."""
        ...

    def set_defaults(
        self,
        chunk_id: str,
        *,
        default_model: list[str],
        default_effort: str | None,
        default_harnesses: list[str],
        transaction: LockedTransaction,
    ) -> None:
        """Repin a not-ready or ready-unclaimed chunk's default model/effort/harnesses, in ``transaction``, which
        locks the chunk's row.

        All three together in one write, never one at a time, so the trio cannot be left
        half-applied at a crash. An empty list / ``None`` is a real value — *express no
        preference*, the minted state — not "leave unchanged"."""
        ...

    def set_intended_migration(
        self, chunk_id: str, *, intended: IntendedMigration | None, transaction: LockedTransaction
    ) -> None:
        """Set, overwrite, or clear a chunk's standing migration intent, in ``transaction``, which locks the
        chunk's row.

        A plain column overwrite, not an append-only fact — the same shape
        :meth:`set_graph` carries. ``intended=None`` clears it; a non-``None`` value
        overwrites. Carries no timestamp — the column records no ``at``, unlike this
        repository's other writes."""
        ...
