"""SQLAlchemy adapter for the store-status seam (package-private; ``bzh:pluggable-seams``)."""

from __future__ import annotations

from alembic.runtime.migration import MigrationContext
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from winter_fleet.foundation.store.migrations import format_revisions
from winter_fleet.foundation.store.status import IStoreStatusReader, StoreStatus


class SqlAlchemyStoreStatusReader:
    """Reads reachability + applied revision from a store engine."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def read_status(self) -> StoreStatus:
        try:
            with self._engine.connect() as conn:
                revision = format_revisions(MigrationContext.configure(conn).get_current_heads())
        except SQLAlchemyError as exc:
            return StoreStatus(reachable=False, revision=None, detail=str(exc))
        return StoreStatus(reachable=True, revision=revision)


# Typecheck-time conformance sentinel (matches the exemplar): pyright rejects the
# return if the adapter drifts from the read-only seam it implements.
_store_status_reader_conforms: type[IStoreStatusReader] = SqlAlchemyStoreStatusReader
