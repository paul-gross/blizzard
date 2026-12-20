"""SQLAlchemy adapter for the ``auth_facts`` repository seam (package-private).

All ``sqlalchemy`` usage is confined here (``bzh:dependency-inversion``); the domain
sees only :class:`~winter_fleet.hub.auth.models.AuthFact`.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import insert, select
from sqlalchemy.engine import Row

from winter_fleet.hub.auth.facts import IWriteAuthFactsRepository
from winter_fleet.hub.auth.models import AuthFact
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.errors import HubStoreConnections


class AuthFactsRepository:
    """Append-only ``auth_facts`` adapter over the hub store."""

    def __init__(self, store: HubStoreConnections) -> None:
        self._store = store

    def list_recent(self, *, limit: int = 50) -> list[AuthFact]:
        with self._store.read("list_recent") as conn:
            rows = conn.execute(select(s.auth_facts).order_by(s.auth_facts.c.id.desc()).limit(limit)).all()
            return [self._fact(row) for row in rows]

    def create(self, fact: AuthFact) -> None:
        with self._store.write("create") as conn:
            conn.execute(
                insert(s.auth_facts).values(
                    kind=fact.kind,
                    actor=fact.actor,
                    subject=fact.subject,
                    detail=fact.detail,
                    recorded_at=fact.recorded_at,
                )
            )

    @staticmethod
    def _fact(row: Row[Any]) -> AuthFact:
        return AuthFact(
            kind=row.kind, actor=row.actor, subject=row.subject, detail=row.detail, recorded_at=row.recorded_at
        )


_auth_facts_repository_conforms: type[IWriteAuthFactsRepository] = AuthFactsRepository
