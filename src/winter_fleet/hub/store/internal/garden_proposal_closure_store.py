"""SQLAlchemy adapter for the garden-proposal closure repository seam.
All ``sqlalchemy`` usage confined here (``bzh:dependency-inversion``)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, Row

from winter_fleet.foundation.garden_proposals import GardenProposalClosureKind, GardenProposalItemOutcome
from winter_fleet.foundation.store.batching import id_batches
from winter_fleet.hub.domain.chunk.model import WorkRef
from winter_fleet.hub.domain.garden.proposals.closure import (
    GardenProposalClosure,
    IWriteGardenProposalClosureRepository,
)
from winter_fleet.hub.domain.garden.proposals.model import garden_proposal_lock
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction, Transaction
from winter_fleet.hub.store.schema import garden_proposal_closures
from winter_fleet.hub.store.scoped import ScopedConnections, statements_of
from winter_fleet.hub.store.transactions import connection_for, connection_in


def insert_garden_proposal_closure_row(
    conn: Connection,
    *,
    proposal_id: str,
    closure: GardenProposalClosureKind,
    reason: str | None,
    closed_by: str,
    at: datetime,
    item_outcome: GardenProposalItemOutcome | None,
    pointer: WorkRef | None,
) -> bool:
    """Writes one ``garden_proposal_closures`` row, on the caller's connection, inside
    the caller's transaction, which holds the proposal's key. Insert-if-absent per
    ``proposal_id``: returns ``False`` and writes nothing when a closure already exists."""
    stmts = statements_of(conn)
    already = conn.execute(
        stmts.select(garden_proposal_closures, garden_proposal_closures.c.id).where(
            garden_proposal_closures.c.proposal_id == proposal_id
        )
    ).first()
    if already is not None:
        return False
    conn.execute(
        stmts.insert(garden_proposal_closures).values(
            proposal_id=proposal_id,
            closure=closure.value,
            reason=reason,
            closed_by=closed_by,
            closed_at=at,
            item_outcome=item_outcome.value if item_outcome is not None else None,
            source=pointer.source if pointer is not None else None,
            ref=pointer.ref if pointer is not None else None,
        )
    )
    return True


class GardenProposalClosureStore:
    """Read-write garden-proposal-closure adapter over the hub store engine — the pass,
    accept-declining-to-mint, and accept-with-mint writes, plus every closure read."""

    def __init__(self, store: ScopedConnections) -> None:
        self._store = store

    def get(self, proposal_id: str, *, transaction: Transaction | None = None) -> GardenProposalClosure | None:
        with connection_in(self._store, transaction, "get") as conn:
            row = conn.execute(
                self._store.select(garden_proposal_closures).where(
                    garden_proposal_closures.c.proposal_id == proposal_id
                )
            ).one_or_none()
        return self._of(row) if row is not None else None

    def get_many(self, proposal_ids: Sequence[str]) -> dict[str, GardenProposalClosure]:
        """`get`'s batched sibling (`bzh:bulk-reconstitution`), one query per `id_batches`
        batch over `proposal_ids`."""
        if not proposal_ids:
            return {}
        result: dict[str, GardenProposalClosure] = {}
        with self._store.read("get_many") as conn:
            for batch in id_batches(proposal_ids):
                rows = conn.execute(
                    self._store.select(garden_proposal_closures).where(
                        garden_proposal_closures.c.proposal_id.in_(batch)
                    )
                ).all()
                result.update({row.proposal_id: self._of(row) for row in rows})
        return result

    def find_by_item(self, source: str, ref: str) -> GardenProposalClosure | None:
        """Filtered on `ix_garden_proposal_closures_tenant_source_ref` — `source`/`ref` are
        null on a pass or a declined accept, so an unminted item never joins a row here
        regardless of what a caller passes."""
        with self._store.read("find_by_item") as conn:
            row = conn.execute(
                self._store.select(garden_proposal_closures).where(
                    garden_proposal_closures.c.source == source, garden_proposal_closures.c.ref == ref
                )
            ).one_or_none()
        return self._of(row) if row is not None else None

    def find_by_items(self, pointers: Sequence[WorkRef]) -> dict[WorkRef, GardenProposalClosure]:
        """`find_by_item`'s batched sibling — pointers are grouped by ``source`` and each
        source's refs batched through a single-column ``ref IN``, filtered on
        `ix_garden_proposal_closures_tenant_source_ref` (``bzh:sql-portable``)."""
        if not pointers:
            return {}
        refs_by_source: dict[str, list[str]] = defaultdict(list)
        for pointer in pointers:
            refs_by_source[pointer.source].append(pointer.ref)
        result: dict[WorkRef, GardenProposalClosure] = {}
        with self._store.read("find_by_items") as conn:
            for source, refs in refs_by_source.items():
                for batch in id_batches(refs):
                    rows = conn.execute(
                        self._store.select(garden_proposal_closures).where(
                            garden_proposal_closures.c.source == source, garden_proposal_closures.c.ref.in_(batch)
                        )
                    ).all()
                    result.update({WorkRef(source=row.source, ref=row.ref): self._of(row) for row in rows})
        return result

    def record_pass(
        self, proposal_id: str, *, reason: str, closed_by: str, at: datetime, transaction: LockedTransaction
    ) -> bool:
        return insert_garden_proposal_closure_row(
            connection_for(self._store, transaction, key=garden_proposal_lock(proposal_id)),
            proposal_id=proposal_id,
            closure=GardenProposalClosureKind.PASSED,
            reason=reason,
            closed_by=closed_by,
            at=at,
            item_outcome=None,
            pointer=None,
        )

    def record_accept_decline(
        self, proposal_id: str, *, reason: str | None, closed_by: str, at: datetime, transaction: LockedTransaction
    ) -> bool:
        return insert_garden_proposal_closure_row(
            connection_for(self._store, transaction, key=garden_proposal_lock(proposal_id)),
            proposal_id=proposal_id,
            closure=GardenProposalClosureKind.ACCEPTED,
            reason=reason,
            closed_by=closed_by,
            at=at,
            item_outcome=GardenProposalItemOutcome.DECLINED,
            pointer=None,
        )

    def record_accept_mint(
        self,
        proposal_id: str,
        *,
        pointer: WorkRef,
        reason: str | None,
        closed_by: str,
        at: datetime,
        transaction: LockedTransaction,
    ) -> bool:
        return insert_garden_proposal_closure_row(
            connection_for(self._store, transaction, key=garden_proposal_lock(proposal_id)),
            proposal_id=proposal_id,
            closure=GardenProposalClosureKind.ACCEPTED,
            reason=reason,
            closed_by=closed_by,
            at=at,
            item_outcome=GardenProposalItemOutcome.MINTED,
            pointer=pointer,
        )

    @staticmethod
    def _of(row: Row[Any]) -> GardenProposalClosure:
        return GardenProposalClosure(
            proposal_id=row.proposal_id,
            closure=GardenProposalClosureKind(row.closure),
            reason=row.reason,
            closed_by=row.closed_by,
            closed_at=row.closed_at,
            item_outcome=GardenProposalItemOutcome(row.item_outcome) if row.item_outcome is not None else None,
            source=row.source,
            ref=row.ref,
        )


_garden_proposal_closure_store_conforms: type[IWriteGardenProposalClosureRepository] = GardenProposalClosureStore
