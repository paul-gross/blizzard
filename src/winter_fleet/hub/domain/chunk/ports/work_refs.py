"""The chunk-work-refs repository seam — the wrapped work items a chunk
holds, and merge-group survivorship over them."""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.chunk.model import ChunkFacts, WorkRef, holds_work_refs
from winter_fleet.hub.domain.kernel.locks import LockKey, LockNamespace
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction, ReadTransaction
from winter_fleet.hub.tenancy import TenantId


def work_ref_lock(pointer: WorkRef) -> LockKey:
    """The keyed lock on ``pointer`` (``bzh:transaction-graduation``): every decision on who holds the pointer takes it.
    Both components are encoded without separator collisions."""
    return LockKey(LockNamespace.WORK_REF, json.dumps([pointer.source, pointer.ref]))


def resolve_live_holder(chunk_ids: Iterable[str], facts: Mapping[str, ChunkFacts]) -> str | None:
    """The live-holder tie-break every liveness read shares (``bzh:domain-takes-objects``):
    the lowest id among ``chunk_ids`` still holding its work refs (:func:`holds_work_refs`) — more than one live
    holder shouldn't happen, so the lowest id picks deterministically. ``chunk_ids`` is
    assumed already stripped of ephemeral holders; a chunk id absent from ``facts``
    reads as :class:`ChunkStatus.READY` (unrecorded facts)."""
    live = sorted(c for c in chunk_ids if holds_work_refs(_status_of(facts.get(c))))
    return live[0] if live else None


def resolve_live_holders(
    pointer_chunk_ids: Iterable[tuple[WorkRef, str]], facts: Mapping[str, ChunkFacts]
) -> dict[WorkRef, str]:
    """`resolve_live_holder`'s batched sibling: groups ``pointer_chunk_ids`` by pointer,
    then resolves each group's holder; a pointer with no live holder has no entry at all,
    never mapped to None."""
    candidates: dict[WorkRef, list[str]] = defaultdict(list)
    for pointer, chunk_id in pointer_chunk_ids:
        candidates[pointer].append(chunk_id)
    result: dict[WorkRef, str] = {}
    for pointer, chunk_ids in candidates.items():
        holder = resolve_live_holder(chunk_ids, facts)
        if holder is not None:
            result[pointer] = holder
    return result


def _status_of(facts: ChunkFacts | None) -> ChunkStatus:
    return facts.status() if facts is not None else ChunkStatus.READY


def held_work_ref_statuses(
    rows: Iterable[tuple[WorkRef, str]], statuses: Mapping[str, ChunkStatus]
) -> dict[WorkRef, ChunkStatus]:
    """Every pointer in ``rows`` — ``(pointer, chunk_id)`` pairs already stripped of ephemeral holders — whose chunk
    still holds its work refs, with that chunk's status; a row whose chunk carries no status in ``statuses`` (minted
    after the statuses were read, or terminal) is excluded."""
    return _held_statuses((pointer, statuses.get(chunk_id)) for pointer, chunk_id in rows)


def _held_statuses(rows: Iterable[tuple[WorkRef, ChunkStatus | None]]) -> dict[WorkRef, ChunkStatus]:
    """Every pointer in ``rows`` whose chunk's status holds its work refs, with that status; no status excludes it."""
    return {pointer: status for pointer, status in rows if status is not None and holds_work_refs(status)}


@domain_model
@dataclass(frozen=True)
class WorkRefsSignature:
    """A cheap aggregate fingerprint of every input the live work refs are read from: per table, its row count
    and, where it has an integer ``id``, its highest. Every table is append-only, so two equal signatures mean no
    live work ref or status moved. No per-row content is read. A corpus signature also carries the latest
    work-source configuration change."""

    marks: tuple[tuple[str, int, int | None], ...]
    source_change: int | None = None


@domain_model
@dataclass(frozen=True)
class TenantWorkRef:
    """One work-ref row of the hub-wide corpus: the pointer, the chunk holding it, and the tenant
    both belong to."""

    tenant: TenantId
    chunk_id: str
    ref: WorkRef


def live_work_ref_statuses(
    rows: Iterable[TenantWorkRef], statuses: Mapping[TenantId, Mapping[str, ChunkStatus]]
) -> dict[WorkRef, ChunkStatus]:
    """Every pointer in ``rows`` whose chunk still holds its work refs, with that chunk's status,
    each chunk's status read from its own tenant's ``statuses``; a row whose tenant or chunk carries
    no status — the chunk minted after the statuses were read, or terminal — is excluded."""
    return _held_statuses((row.ref, statuses.get(row.tenant, {}).get(row.chunk_id)) for row in rows)


class IReadWorkRefsCorpus(Protocol):
    """The open tenants' live work refs."""

    def live_work_refs(self, tenants: Collection[TenantId] | None = None) -> Sequence[TenantWorkRef]:
        """The work-ref rows whose chunk is neither grouped away nor deleted, of every open tenant (``None``)
        or of the open tenants among ``tenants``; an empty collection reads nothing."""
        ...

    def live_work_refs_signature(self) -> Mapping[TenantId, WorkRefsSignature]:
        """A one-statement, hub-wide read of each tenant's fingerprint of what :meth:`live_work_refs`
        and the status derivation read, plus the latest work-source configuration change. Tenants
        represented only by work-source changes are included; a tenant holding none of those rows
        has no entry."""
        ...


class IReadChunkWorkRefsRepository(Protocol):
    """Read-only chunk-work-refs access. Holds no liveness decision: each read returns raw holder rows, and the
    domain resolves them against chunk facts (:func:`resolve_live_holders`, :func:`held_work_ref_statuses`)."""

    def holder_candidates(
        self, pointers: Iterable[WorkRef], *, transaction: ReadTransaction | None = None
    ) -> list[tuple[WorkRef, str]]:
        """Every ``(pointer, chunk_id)`` pair naming one of ``pointers`` whose chunk might still hold it — neither
        ephemeral nor settled terminal, a sound prefilter (``bzh:live-set-read``) whose survivors the domain
        resolves by status. Joins ``transaction`` when one is given."""
        ...

    def held_work_refs(self) -> list[tuple[WorkRef, str]]:
        """Every ``(pointer, chunk_id)`` row of the tenant whose chunk is neither grouped away nor deleted."""
        ...

    def live_work_refs_signature(self) -> WorkRefsSignature:
        """A one-statement fingerprint of what :meth:`held_work_refs` and the live statuses read — equal
        signatures mean the tenant's live work refs are unchanged."""
        ...


class IWriteChunkWorkRefsRepository(IReadChunkWorkRefsRepository, Protocol):
    """Read-write chunk-work-refs access."""

    def add_work_refs(
        self, chunk_id: str, pointers: list[WorkRef], *, at: datetime, transaction: LockedTransaction
    ) -> None:
        """Fold work refs into a group survivor, de-duped by (source, ref), in ``transaction``, which locks the
        survivor's row."""
        ...
