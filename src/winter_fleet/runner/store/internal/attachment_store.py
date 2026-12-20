"""SQLAlchemy adapter for the attachment repository seam (package-private)."""

from __future__ import annotations

from datetime import datetime

import sqlalchemy as sa
from sqlalchemy import func

from winter_fleet.foundation.logging import get_logger
from winter_fleet.runner.leases.operator_requests import IWriteAttachmentRepository
from winter_fleet.runner.store.internal.transactions import connection_for, connection_in
from winter_fleet.runner.store.schema import attachments
from winter_fleet.runner.store.scoped import RunnerStoreConnections
from winter_fleet.runner.transactions import LockedRunnerTransaction, RunnerReadTransaction

#: The area whose tables this module writes, matched against each table's ``info["owner"]``.
AREA = "attachments"

_log = get_logger("winter_fleet.runner.store")


class AttachmentStore:
    """Read-write attachment adapter over the runner store engine."""

    def __init__(self, store: RunnerStoreConnections) -> None:
        self._store = store

    def attachments_for_lease(
        self, lease_id: str, *, transaction: RunnerReadTransaction | None = None
    ) -> dict[str, str]:
        st = self._store
        newest = (
            st.select(attachments, attachments.c.name, func.max(attachments.c.id).label("id"))
            .where(attachments.c.lease_id == lease_id)
            .group_by(attachments.c.name)
            .subquery()
        )
        stmt = st.select(
            sa.join(attachments, newest, attachments.c.id == newest.c.id), attachments.c.name, attachments.c.content
        )
        with connection_in(self._store, transaction, "attachments_for_lease") as conn:
            rows = conn.execute(stmt).all()
        return {str(r.name): str(r.content) for r in rows}

    def attachment_names_for_lease(self, lease_id: str) -> set[str]:
        # The names-only equivalent of `attachments_for_lease` above — no `max(id)`/join
        # needed, since which names are attached does not depend on which content is newest.
        stmt = self._store.select(attachments, attachments.c.name).distinct().where(attachments.c.lease_id == lease_id)
        return {str(r.name) for r in self._store.all(stmt)}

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
        # Commits with the unit, never alone: the admission check and this insert are one lease-locked transaction.
        stmt = self._store.insert(attachments).values(
            lease_id=lease_id,
            chunk_id=chunk_id,
            node_id=node_id,
            epoch=epoch,
            name=name,
            content=content,
            attached_at=attached_at,
        )
        connection_for(self._store, transaction, lease=lease_id).execute(stmt)
        _log.info("attachment recorded", lease_id=lease_id, name=name)


_attachment_store_conforms: type[IWriteAttachmentRepository] = AttachmentStore
