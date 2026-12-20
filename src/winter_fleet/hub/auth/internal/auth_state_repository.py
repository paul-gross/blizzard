"""SQLAlchemy adapter for the ``auth_state`` repository seam (package-private).

All ``sqlalchemy`` usage is confined here (``bzh:dependency-inversion``); the domain
sees only :class:`~winter_fleet.hub.auth.models.AuthStateEntry`.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import delete, insert, select
from sqlalchemy.engine import Row
from sqlalchemy.exc import IntegrityError

from winter_fleet.hub.auth.auth_state import IWriteAuthStateRepository
from winter_fleet.hub.auth.errors import RepoErrorFactory
from winter_fleet.hub.auth.models import AuthStateEntry
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.errors import HubStoreConnections


class AuthStateRepository:
    """Read-write ``auth_state`` adapter over the hub store."""

    def __init__(self, store: HubStoreConnections, errors: RepoErrorFactory) -> None:
        self._store = store
        self._errors = errors

    # --- reads ----------------------------------------------------------

    def get(self, state: str) -> AuthStateEntry | None:
        with self._store.read("get") as conn:
            row = conn.execute(select(s.auth_state).where(s.auth_state.c.state == state)).one_or_none()
            return self._entry(row) if row is not None else None

    # --- writes -----------------------------------------------------------

    def create(self, entry: AuthStateEntry) -> None:
        try:
            with self._store.write("create", expect=(IntegrityError,)) as conn:
                conn.execute(
                    insert(s.auth_state).values(
                        state=entry.state,
                        kind=entry.kind,
                        provider_name=entry.provider_name,
                        return_to=entry.return_to,
                        code_challenge=entry.code_challenge,
                        created_at=entry.created_at,
                        expires_at=entry.expires_at,
                        user_id=entry.user_id,
                        invitation_token_hash=entry.invitation_token_hash,
                    )
                )
        except IntegrityError as exc:
            raise self._errors.from_integrity_error(
                exc, "failed to create auth_state entry (state collision)", operation="create"
            ) from exc

    def consume(self, state: str) -> AuthStateEntry | None:
        # DELETE ... RETURNING keeps the delete atomic with the read (pinned by
        # tests/component/hub/auth/internal/test_repositories.py
        # ::test_auth_state_consume_is_single_use_under_concurrent_callers).
        with self._store.write("consume") as conn:
            row = conn.execute(
                delete(s.auth_state).where(s.auth_state.c.state == state).returning(*s.auth_state.c)
            ).one_or_none()
            return self._entry(row) if row is not None else None

    # --- helpers ------------------------------------------------------------

    @staticmethod
    def _entry(row: Row[Any]) -> AuthStateEntry:
        return AuthStateEntry(
            state=row.state,
            kind=row.kind,
            provider_name=row.provider_name,
            return_to=row.return_to,
            code_challenge=row.code_challenge,
            created_at=row.created_at,
            expires_at=row.expires_at,
            user_id=row.user_id,
            invitation_token_hash=row.invitation_token_hash,
        )


_auth_state_repository_conforms: type[IWriteAuthStateRepository] = AuthStateRepository
