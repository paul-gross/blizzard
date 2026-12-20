"""SQLAlchemy adapter for the secret repository seams (package-private).

All ``sqlalchemy`` usage is confined here (``bzh:dependency-inversion``). Ciphertext and
nonce are stored as base64 ``Text`` (``bzh:sql-portable``) and leave this module only
through :meth:`SecretStore.get_sealed`. Retired derives from the append-only
``secret_lifecycle_facts`` table, newest-fact-wins per name."""

from __future__ import annotations

import base64
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import Row
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from winter_fleet.foundation.secrets.sealing import (
    IResealSecretRepository,
    ISealedSecretRepository,
    Reseal,
    SealedSecret,
    SealedValue,
    SecretRotationConflict,
)
from winter_fleet.foundation.store.batching import id_batches
from winter_fleet.hub.domain.config.changes import ConfigChange
from winter_fleet.hub.domain.config.secrets import (
    IWriteSecretRepository,
    SecretAlreadyExists,
    SecretMetadata,
    SecretRevisionConflict,
    secret_lock,
)
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction, Transaction

# Appends the config audit record on the caller's connection, atomically with the write.
# ast-grep-ignore: bzh:hub-store-adapter-imports
from winter_fleet.hub.store.internal.config_change_store import append_change
from winter_fleet.hub.store.internal.newest_fact import newest_retired_select
from winter_fleet.hub.store.schema import secret_lifecycle_facts, secrets
from winter_fleet.hub.store.scoped import ScopedConnections, statements_of
from winter_fleet.hub.store.transactions import connection_for, connection_in

_METADATA = (
    secrets.c.name,
    secrets.c.revision,
    secrets.c.replaced_at,
    secrets.c.replaced_by,
    secrets.c.created_at,
)


def insert_secret(
    conn: Connection, name: str, *, sealed: SealedValue, at: datetime, by: str, change: ConfigChange
) -> None:
    """The create body at revision 1, inside the caller's transaction; a taken name raises :class:`IntegrityError`."""
    conn.execute(
        statements_of(conn)
        .insert(secrets)
        .values(
            name=name,
            **_sealed_columns(sealed),
            revision=1,
            replaced_at=at,
            replaced_by=by,
            created_at=at,
        )
    )
    append_change(conn, change)


def record_lifecycle_fact(
    conn: Connection, name: str, *, retired: bool, at: datetime, by: str, change: ConfigChange
) -> None:
    """The retire/enable body, inside the caller's transaction."""
    conn.execute(
        statements_of(conn).insert(secret_lifecycle_facts).values(name=name, retired=retired, set_at=at, set_by=by)
    )
    append_change(conn, change)


class SecretStore:
    """Read-write secret adapter over the hub store."""

    def __init__(self, store: ScopedConnections) -> None:
        self._store = store

    def create(self, name: str, *, sealed: SealedValue, at: datetime, by: str, change: ConfigChange) -> SecretMetadata:
        try:
            with self._store.write("create", expect=(IntegrityError,)) as conn:
                insert_secret(conn, name, sealed=sealed, at=at, by=by, change=change)
        except IntegrityError as exc:
            raise SecretAlreadyExists(name) from exc
        return SecretMetadata(name=name, revision=1, replaced_at=at, replaced_by=by, created_at=at, retired=False)

    def replace(
        self, name: str, *, from_revision: int, sealed: SealedValue, at: datetime, by: str, change: ConfigChange
    ) -> SecretMetadata:
        with self._store.write("replace") as conn:
            moved = conn.execute(
                self._store.update(secrets)
                .where(secrets.c.name == name, secrets.c.revision == from_revision)
                .values(**_sealed_columns(sealed), revision=from_revision + 1, replaced_at=at, replaced_by=by)
            ).rowcount
            row = conn.execute(self._store.select(secrets, *_METADATA).where(secrets.c.name == name)).one()
            if moved == 1:
                append_change(conn, change)
            # Projects the retired fact into the returned metadata; the write refuses on the revision alone.
            # ast-grep-ignore: bzh:store-refuses-stale
            retired = name in self._retired_among(conn, [name])
        if moved != 1:
            raise SecretRevisionConflict(name, current=row.revision)
        return self._of(row, retired=retired)

    def get(self, name: str) -> SecretMetadata | None:
        with self._store.read("get") as conn:
            row = conn.execute(self._store.select(secrets, *_METADATA).where(secrets.c.name == name)).one_or_none()
            retired = row is not None and name in self._retired_among(conn, [name])
        return self._of(row, retired=retired) if row is not None else None

    def get_many(self, names: list[str], *, transaction: Transaction | None = None) -> dict[str, SecretMetadata]:
        if not names:
            return {}
        found: dict[str, SecretMetadata] = {}
        with connection_in(self._store, transaction, "get_many") as conn:
            for batch in id_batches(names):
                rows = conn.execute(self._store.select(secrets, *_METADATA).where(secrets.c.name.in_(batch))).all()
                retired = self._retired_among(conn, batch)
                found.update({row.name: self._of(row, retired=row.name in retired) for row in rows})
        return found

    def list_all(self) -> list[SecretMetadata]:
        with self._store.read("list_all") as conn:
            rows = conn.execute(self._store.select(secrets, *_METADATA).order_by(secrets.c.name)).all()
            retired = self._retired_among(conn, None)
        return [self._of(row, retired=row.name in retired) for row in rows]

    def is_retired(self, name: str) -> bool:
        return name in self.retired_names([name])

    def retired_names(self, names: Sequence[str] | None = None) -> set[str]:
        if names is not None and not names:
            return set()
        with self._store.read("retired_names") as conn:
            return self._retired_among(conn, names)

    def _retired_among(self, conn: Connection, names: Sequence[str] | None) -> set[str]:
        """Every name of ``names`` (all when ``None``) whose newest lifecycle fact reads retired —
        the one derivation :meth:`retired_names` and every metadata load share."""
        facts = secret_lifecycle_facts
        found: set[str] = set()
        for batch in id_batches(list(dict.fromkeys(names))) if names is not None else [None]:
            found.update(conn.execute(newest_retired_select(self._store, facts, facts.c.name, batch)).scalars())
        return found

    def key_ids_in_use(self) -> set[str]:
        with self._store.read("key_ids_in_use") as conn:
            return set(conn.execute(self._store.select(secrets, secrets.c.key_id).distinct()).scalars())

    def get_sealed(self, name: str) -> SealedSecret | None:
        with self._store.read("get_sealed") as conn:
            row = conn.execute(
                self._store.select(
                    secrets, secrets.c.name, secrets.c.revision, secrets.c.key_id, secrets.c.ciphertext, secrets.c.nonce
                ).where(secrets.c.name == name)
            ).one_or_none()
        return self._sealed_of(row) if row is not None else None

    @staticmethod
    def _sealed_of(row: Row[Any]) -> SealedSecret:
        return SealedSecret(
            name=row.name,
            revision=row.revision,
            sealed=SealedValue(
                key_id=row.key_id,
                ciphertext=base64.b64decode(row.ciphertext),
                nonce=base64.b64decode(row.nonce),
            ),
        )

    def list_sealed(self) -> list[SealedSecret]:
        with self._store.read("list_sealed") as conn:
            rows = conn.execute(
                self._store.select(
                    secrets, secrets.c.name, secrets.c.revision, secrets.c.key_id, secrets.c.ciphertext, secrets.c.nonce
                ).order_by(secrets.c.name)
            ).all()
        return [self._sealed_of(row) for row in rows]

    def reseal(self, changes: list[Reseal]) -> None:
        with self._store.write("reseal", expect=(SecretRotationConflict,)) as conn:
            for change in changes:
                moved = conn.execute(
                    self._store.update(secrets)
                    .where(
                        secrets.c.name == change.name,
                        secrets.c.revision == change.revision,
                        secrets.c.key_id == change.from_key_id,
                    )
                    .values(**_sealed_columns(change.sealed))
                ).rowcount
                if moved != 1:
                    raise SecretRotationConflict(change.name)

    def record_lifecycle(
        self, name: str, *, retired: bool, at: datetime, by: str, change: ConfigChange, transaction: LockedTransaction
    ) -> None:
        conn = connection_for(self._store, transaction, key=secret_lock(name))
        record_lifecycle_fact(conn, name, retired=retired, at=at, by=by, change=change)

    @staticmethod
    def _of(row: Row[Any], *, retired: bool) -> SecretMetadata:
        return SecretMetadata(
            name=row.name,
            revision=row.revision,
            replaced_at=row.replaced_at,
            replaced_by=row.replaced_by,
            created_at=row.created_at,
            retired=retired,
        )


def _sealed_columns(sealed: SealedValue) -> dict[str, str]:
    return {
        "key_id": sealed.key_id,
        "ciphertext": base64.b64encode(sealed.ciphertext).decode("ascii"),
        "nonce": base64.b64encode(sealed.nonce).decode("ascii"),
    }


_secret_store_conforms: type[IWriteSecretRepository] = SecretStore


_sealed_secret_store_conforms: type[ISealedSecretRepository] = SecretStore


_reseal_secret_store_conforms: type[IResealSecretRepository] = SecretStore
