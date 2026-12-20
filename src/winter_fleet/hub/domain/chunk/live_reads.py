"""The chunk liveness reads: who holds a work ref, and which escalations are open.

Each composes a raw-row read port with the facts read port and decides from facts in the domain
(``bzh:domain-orchestration-split``): the stores return candidates, never a liveness verdict."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.hub.domain.chunk.model import ChunkFacts, EscalationOpen, WorkRef
from winter_fleet.hub.domain.chunk.ports.escalations import IReadChunkEscalationsRepository, open_escalations
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.work_refs import (
    IReadChunkWorkRefsRepository,
    held_work_ref_statuses,
    resolve_live_holders,
)
from winter_fleet.hub.domain.kernel.transactions import ReadTransaction
from winter_fleet.hub.domain.projects.model import ProjectId


class LiveHolderReads:
    """Which live chunk holds each work ref, and every work ref the tenant's live chunks hold."""

    def __init__(self, *, work_refs: IReadChunkWorkRefsRepository, facts: IReadChunkFactsRepository) -> None:
        self._work_refs = work_refs
        self._facts = facts

    def live_holders(
        self, pointers: Iterable[WorkRef], *, transaction: ReadTransaction | None = None
    ) -> dict[WorkRef, str]:
        """Every pointer with a live (non-terminal) chunk holding it, keyed by pointer; a pointer with no live holder
        has no entry at all, never mapped to None. Both reads join ``transaction`` when one is given."""
        return self.live_holders_with_facts(pointers, transaction=transaction)[0]

    def live_holders_with_facts(
        self,
        pointers: Iterable[WorkRef],
        *,
        known: Mapping[str, ChunkFacts] | None = None,
        also: Iterable[str] = (),
        transaction: ReadTransaction | None = None,
    ) -> tuple[dict[WorkRef, str], dict[str, ChunkFacts]]:
        """:meth:`live_holders`, plus the status facts its one status read returned: every candidate's not in
        ``known`` — facts the caller already holds — and every chunk in ``also``'s, so a caller needing other chunks'
        statuses reads them in the same statement. Both reads join ``transaction`` when one is given."""
        known = known or {}
        candidates = self._work_refs.holder_candidates(pointers, transaction=transaction)
        wanted = sorted(({chunk_id for _, chunk_id in candidates} | set(also)) - known.keys())
        read = self._facts.status_facts_for(wanted, transaction=transaction) if wanted else {}
        return resolve_live_holders(candidates, {**read, **known}), read

    def find_live_holder(self, pointer: WorkRef, *, transaction: ReadTransaction | None = None) -> str | None:
        """The chunk_id of a live (non-terminal) chunk holding ``pointer``, or None."""
        return self.live_holders([pointer], transaction=transaction).get(pointer)

    def live_work_refs(self) -> dict[WorkRef, ChunkStatus]:
        """Every work ref held by one of the tenant's live (non-terminal) chunks, with that chunk's derived status.
        The statuses are read before the rows, so a chunk minted in between carries none and is excluded."""
        statuses = self._facts.load_live_statuses()
        return held_work_ref_statuses(self._work_refs.held_work_refs(), statuses)


class OpenEscalationReads:
    """The tenant's open escalations."""

    def __init__(self, *, escalations: IReadChunkEscalationsRepository, facts: IReadChunkFactsRepository) -> None:
        self._escalations = escalations
        self._facts = facts

    def list_open_escalations(
        self, *, project: ProjectId | None = None, chunk_id: str | None = None
    ) -> list[EscalationOpen]:
        """Open escalations for the project and/or chunk, decided by :func:`open_escalations`."""
        candidates = self._escalations.escalation_candidates(project=project, chunk_id=chunk_id)
        return open_escalations(candidates, self._facts.status_facts_for(candidates))
