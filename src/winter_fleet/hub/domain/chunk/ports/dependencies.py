"""The chunk-dependencies repository seam — the declared dependent-on-prerequisite
edges between chunks."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import NamedTuple, Protocol

from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.chunk.model import DependencyEdge
from winter_fleet.hub.domain.kernel.locks import LockKey, LockNamespace
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction, ReadTransaction, Transaction

DEPENDENCIES_LOCK = LockKey(LockNamespace.CHUNK_DEPENDENCIES, "standing")


@domain_model
class FoldMint(NamedTuple):
    """One edge a fold mints: the remapped pair, carrying the instant the edge it replaces
    was first declared — the fold's own instant stamps only the release."""

    dependent_chunk_id: str
    prerequisite_chunk_id: str
    declared_at: datetime


@domain_model
@dataclass(frozen=True)
class FoldTarget:
    """One folded chunk's own release/mint split for a single fold's dependency-edge
    rewrite."""

    chunk_id: str
    release: list[str]
    mint: list[FoldMint]


class IReadChunkDependenciesRepository(Protocol):
    """Read-only chunk-dependencies access. Answers four questions and no more: the
    fleet's standing edges, the standing edge for one ordered pair, one chunk's own
    standing edges in either role, and the standing edges of a set of dependents."""

    def list_standing_edges(self, *, transaction: Transaction | None = None) -> list[DependencyEdge]:
        """Every currently-unreleased edge across the fleet; on ``transaction``'s unit when given."""
        ...

    def standing_edge(self, dependent_chunk_id: str, prerequisite_chunk_id: str) -> DependencyEdge | None:
        """The standing (unreleased) edge for this ordered pair, or ``None`` — at most
        one holds at a time, a domain-held invariant with no database constraint
        behind it (a released pair may carry other, released rows)."""
        ...

    def standing_edges_for_dependents(self, dependent_chunk_ids: Sequence[str]) -> list[DependencyEdge]:
        """`list_standing_edges`'s narrowed sibling (`bzh:bulk-reconstitution`) — every
        standing edge whose dependent is among ``dependent_chunk_ids``, bounded by those
        dependents rather than the fleet's edge history. Same order as
        :meth:`list_standing_edges`."""
        ...

    def standing_edges_for(self, chunk_id: str, *, transaction: ReadTransaction | None = None) -> list[DependencyEdge]:
        """Every standing edge naming ``chunk_id``, as dependent or as prerequisite alike,
        bounded by ``chunk_id``'s own edge count rather than the
        fleet's. Same order as :meth:`list_standing_edges`."""
        ...


class IWriteChunkDependenciesRepository(IReadChunkDependenciesRepository, Protocol):
    """Read-write chunk-dependencies access."""

    def release_outgoing(self, chunk_id: str, *, by: str, at: datetime, transaction: LockedTransaction) -> None:
        """Release outgoing edges under the chunk and :data:`DEPENDENCIES_LOCK` locks."""
        ...

    def declare(
        self,
        dependent_chunk_id: str,
        prerequisite_chunk_id: str,
        *,
        by: str,
        at: datetime,
        transaction: LockedTransaction,
    ) -> DependencyEdge:
        """Mint a fresh standing edge for this ordered pair — always a new row, never a
        revive of a previously-released one — in a unit whose ``transaction`` locks both
        endpoints and :data:`DEPENDENCIES_LOCK` (``bzh:store-exclusive-write``). The caller has already checked that
        declaring is admitted and closes no cycle."""
        ...

    def release(
        self,
        dependent_chunk_id: str,
        prerequisite_chunk_id: str,
        *,
        by: str,
        at: datetime,
        transaction: LockedTransaction,
    ) -> DependencyEdge | None:
        """Set ``released_at``/``released_by`` together, once, on the standing edge for
        this ordered pair under :data:`DEPENDENCIES_LOCK`. A no-op returning ``None`` when no edge stands."""
        ...

    def record_fold(
        self,
        targets: list[FoldTarget],
        *,
        grouped_into: str,
        by: str,
        at: datetime,
        transaction: LockedTransaction,
    ) -> dict[str, int]:
        """Fold every target's dependency edges per its own release/mint split, atomically
        with recording each target's own ``chunk.grouped`` row, in a unit whose
        ``transaction`` locks :data:`DEPENDENCIES_LOCK`, ``grouped_into`` and every target
        (``bzh:store-exclusive-write``). The split and cycle check are already done. Returns each target's
        freshly-inserted ``chunk_grouped.id``."""
        ...
