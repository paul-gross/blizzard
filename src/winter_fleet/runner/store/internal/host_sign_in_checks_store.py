"""``sign_in_checks`` adapter over ``RunnerStoreConnections`` (package-private).

Implements :class:`~winter_fleet.runner.auth.sign_in_checks.ISignInRecords`. Each write is one statement-pair in one
transaction — an update, then an insert when no row was there — so no crash leaves a partial record."""

from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import select

from winter_fleet.runner.auth.sign_in_checks import ISignInRecords, SignInRecord
from winter_fleet.runner.store.schema import sign_in_checks
from winter_fleet.runner.store.scoped import RunnerStoreConnections

#: The area whose tables this module writes, matched against each table's ``info["owner"]``.
AREA = "sign_in_checks"


class SignInChecksStore:
    """Read-write ``sign_in_checks`` adapter over ``RunnerStoreConnections``."""

    def __init__(self, store: RunnerStoreConnections) -> None:
        self._store = store

    def record(self, user_id: str) -> SignInRecord:
        with self._store.connect() as conn:
            row = conn.execute(select(sign_in_checks).where(sign_in_checks.c.user_id == user_id)).first()
        if row is None:
            return SignInRecord(user_id=user_id)
        return SignInRecord(
            user_id=user_id,
            confirmed_at=row.confirmed_at,
            role=row.role,
            verbs=tuple(json.loads(row.verbs)) if row.verbs is not None else None,
            refused_at=row.refused_at,
        )

    def confirm(self, user_id: str, *, at: datetime, role: str, verbs: tuple[str, ...] | None) -> None:
        self._write(user_id, confirmed_at=at, role=role, verbs=json.dumps(list(verbs)) if verbs is not None else None)

    def refuse(self, user_id: str, *, at: datetime) -> None:
        self._write(user_id, refused_at=at)

    def _write(self, user_id: str, **values: object) -> None:
        with self._store.begin() as conn:
            updated = conn.execute(
                sign_in_checks.update().where(sign_in_checks.c.user_id == user_id).values(**values)
            ).rowcount
            if not updated:
                conn.execute(sign_in_checks.insert().values(user_id=user_id, **values))


_sign_in_records_conforms: type[ISignInRecords] = SignInChecksStore
