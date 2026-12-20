"""SQLAlchemy adapter for the superuser-bootstrap repository seam (package-private).

All ``sqlalchemy`` usage is confined here (``bzh:dependency-inversion``); the domain
sees only :class:`~winter_fleet.hub.auth.models.SuperuserBootstrap`. There is at most one
row at rest: :meth:`upsert` deletes-then-inserts in one transaction (``bzh:sql-portable``)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import delete, insert, select
from sqlalchemy.engine import Row

from winter_fleet.hub.auth.models import SuperuserBootstrap
from winter_fleet.hub.auth.superuser_bootstrap import IWriteSuperuserBootstrapRepository
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.errors import HubStoreConnections


class SuperuserBootstrapRepository:
    """Read-write adapter over the ``superuser_bootstrap`` singleton row."""

    def __init__(self, store: HubStoreConnections) -> None:
        self._store = store

    # --- reads ----------------------------------------------------------

    def get(self) -> SuperuserBootstrap | None:
        with self._store.read("get") as conn:
            row = conn.execute(select(s.superuser_bootstrap)).first()
            return self._bootstrap(row) if row is not None else None

    # --- writes -----------------------------------------------------------

    def upsert(self, bootstrap: SuperuserBootstrap) -> None:
        with self._store.write("upsert") as conn:
            conn.execute(delete(s.superuser_bootstrap))
            conn.execute(
                insert(s.superuser_bootstrap).values(
                    email=bootstrap.email,
                    claimed_user_id=bootstrap.claimed_user_id,
                    updated_at=bootstrap.updated_at,
                )
            )

    def clear(self) -> None:
        with self._store.write("clear") as conn:
            conn.execute(delete(s.superuser_bootstrap))

    # --- helpers ------------------------------------------------------------

    @staticmethod
    def _bootstrap(row: Row[Any]) -> SuperuserBootstrap:
        return SuperuserBootstrap(email=row.email, claimed_user_id=row.claimed_user_id, updated_at=row.updated_at)


_superuser_bootstrap_repository_conforms: type[IWriteSuperuserBootstrapRepository] = SuperuserBootstrapRepository
