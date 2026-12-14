"""SQLAlchemy adapter for the runner hub-token repository seam (package-private).

Host-scoped: ``runner_hub_tokens`` outlives a runner's identity row, so it is a host table, and every statement here
names its runner explicitly. Ciphertext and nonce are stored as base64 ``Text`` (``bzh:sql-portable``)."""

from __future__ import annotations

import base64
from collections.abc import Callable
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, inspect, select
from sqlalchemy.exc import DBAPIError, IntegrityError

from blizzard.foundation.logging import get_logger
from blizzard.foundation.secrets.sealing import SealedValue
from blizzard.foundation.store.units import create_in_unit
from blizzard.runner.hosting.ports import IWriteAdmittedHubToken
from blizzard.runner.hub.sealed_tokens import FIRST_REVISION, IWriteHubTokenRepository, SealedHubToken
from blizzard.runner.store.internal.row_transfer import handle_of, removal_of
from blizzard.runner.store.internal.transactions import connection_for
from blizzard.runner.store.schema import runner_hub_tokens
from blizzard.runner.store.scoped import RunnerStoreConnections
from blizzard.runner.transactions import RunnerTransaction
from blizzard.runner.transfer.rows import (
    IRunnerRemovalHandle,
    IRunnerTransferHandle,
    IWriteCarriedHubTokenRepository,
)

_log = get_logger("blizzard.runner.store")


class HostHubTokenStore:
    """Read-write adapter over the host's sealed runner hub tokens."""

    def __init__(self, store: RunnerStoreConnections) -> None:
        self._store = store

    def sealed(self, runner_id: str) -> SealedHubToken | None:
        with self._store.connect() as conn:
            try:
                return _held(conn, runner_id)
            except DBAPIError:
                conn.rollback()
                if runner_hub_tokens.name in inspect(conn).get_table_names():
                    raise
                return None

    def key_ids(self) -> frozenset[str]:
        with self._store.connect() as conn:
            if runner_hub_tokens.name not in inspect(conn).get_table_names():
                return frozenset()
            return frozenset(
                str(key_id) for key_id in conn.execute(select(runner_hub_tokens.c.key_id).distinct()).scalars()
            )

    def held_runner_ids(self) -> frozenset[str]:
        with self._store.connect() as conn:
            if runner_hub_tokens.name not in inspect(conn).get_table_names():
                return frozenset()
            return frozenset(
                str(runner_id) for runner_id in conn.execute(select(runner_hub_tokens.c.runner_id)).scalars()
            )

    def seal_if_absent(
        self, runner_id: str, sealed: SealedValue, *, at: datetime, transaction: RunnerTransaction | None = None
    ) -> bool:
        if transaction is not None:
            inserted = _seal_in_unit(connection_for(self._store, transaction), runner_id, sealed, at=at)
        else:
            try:
                with self._store.begin() as conn:
                    inserted = seal_if_absent_locked(conn, runner_id, sealed, at=at)
            except IntegrityError:
                inserted = False
        if inserted:
            _log.info("runner hub token sealed", runner_id=runner_id, revision=FIRST_REVISION, key_id=sealed.key_id)
        return inserted

    def replace(self, runner_id: str, seal: Callable[[int], SealedValue], *, at: datetime) -> int:
        try:
            revision, sealed = self._replace_once(runner_id, seal, at=at)
        except IntegrityError:
            # A concurrent first replacement inserted the row; this one now finds it and writes the next revision.
            revision, sealed = self._replace_once(runner_id, seal, at=at)
        _log.info("runner hub token replaced", runner_id=runner_id, revision=revision, key_id=sealed.key_id)
        return revision

    def _replace_once(
        self, runner_id: str, seal: Callable[[int], SealedValue], *, at: datetime
    ) -> tuple[int, SealedValue]:
        with self._store.begin() as conn:
            # Take an existing row's write lock before reading its revision, so two replacements of it serialize.
            locked = conn.execute(
                runner_hub_tokens.update()
                .where(runner_hub_tokens.c.runner_id == runner_id)
                .values(revision=runner_hub_tokens.c.revision)
            ).rowcount
            if not locked:
                sealed = seal(FIRST_REVISION)
                conn.execute(
                    runner_hub_tokens.insert().values(
                        runner_id=runner_id, revision=FIRST_REVISION, updated_at=at, **_sealed_columns(sealed)
                    )
                )
                return FIRST_REVISION, sealed
            revision = int(
                conn.execute(
                    select(runner_hub_tokens.c.revision).where(runner_hub_tokens.c.runner_id == runner_id)
                ).scalar_one()
                + 1
            )
            sealed = seal(revision)
            conn.execute(
                runner_hub_tokens.update()
                .where(runner_hub_tokens.c.runner_id == runner_id)
                .values(revision=revision, updated_at=at, **_sealed_columns(sealed))
            )
            return revision, sealed

    def seal_carried_locked(self, handle: IRunnerTransferHandle, sealed: SealedValue, *, at: datetime) -> bool:
        copy = handle_of(handle)
        carried = seal_if_absent_locked(copy.destination, copy.runner_id, sealed, at=at)
        _log.info("runner hub token carried", runner_id=copy.runner_id, sealed=carried, key_id=sealed.key_id)
        return carried

    def drop(self, runner_id: str) -> bool:
        with self._store.begin() as conn:
            dropped = _drop_locked(conn, runner_id)
        if dropped:
            _log.info("runner hub token dropped", runner_id=runner_id)
        return dropped

    def drop_removed_locked(self, handle: IRunnerRemovalHandle) -> bool:
        removal = removal_of(handle)
        dropped = _drop_locked(removal.conn, removal.runner_id)
        _log.info("removed runner hub token dropped", runner_id=removal.runner_id, dropped=dropped)
        return dropped


def _drop_locked(conn: Connection, runner_id: str) -> bool:
    """Delete the runner's row on ``conn``'s open transaction, unless the store is behind head and lacks the table;
    whether a row was deleted."""
    if runner_hub_tokens.name not in inspect(conn).get_table_names():
        return False
    return bool(conn.execute(runner_hub_tokens.delete().where(runner_hub_tokens.c.runner_id == runner_id)).rowcount)


class _AlreadySealed(Exception):
    """A concurrent first seal inserted the runner's row before this one."""


def _seal_in_unit(conn: Connection, runner_id: str, sealed: SealedValue, *, at: datetime) -> bool:
    """Insert the runner's first row in the caller's unit unless one exists, under a savepoint, so a lost first insert
    reads as already sealed and leaves the unit usable; whether it was inserted."""
    if _held(conn, runner_id) is not None:
        return False

    def insert(unit: Connection) -> None:
        unit.execute(
            runner_hub_tokens.insert().values(
                runner_id=runner_id, revision=FIRST_REVISION, updated_at=at, **_sealed_columns(sealed)
            )
        )

    try:
        create_in_unit(
            conn,
            insert,
            holder=select(runner_hub_tokens.c.runner_id).where(runner_hub_tokens.c.runner_id == runner_id),
            taken=_AlreadySealed(),
        )
    except _AlreadySealed:
        return False
    return True


def seal_if_absent_locked(conn: Connection, runner_id: str, sealed: SealedValue, *, at: datetime) -> bool:
    """Insert the runner's row at :data:`FIRST_REVISION` on ``conn``'s open transaction unless one exists; whether it
    was inserted."""
    if _held(conn, runner_id) is not None:
        return False
    conn.execute(
        runner_hub_tokens.insert().values(
            runner_id=runner_id, revision=FIRST_REVISION, updated_at=at, **_sealed_columns(sealed)
        )
    )
    return True


def _held(conn: Connection, runner_id: str) -> SealedHubToken | None:
    row = conn.execute(select(runner_hub_tokens).where(runner_hub_tokens.c.runner_id == runner_id)).first()
    if row is None:
        return None
    return SealedHubToken(
        runner_id=str(row.runner_id),
        revision=int(row.revision),
        sealed=SealedValue(
            key_id=str(row.key_id), ciphertext=base64.b64decode(row.ciphertext), nonce=base64.b64decode(row.nonce)
        ),
        updated_at=row.updated_at,
    )


def _sealed_columns(sealed: SealedValue) -> dict[str, Any]:
    return {
        "key_id": sealed.key_id,
        "ciphertext": base64.b64encode(sealed.ciphertext).decode("ascii"),
        "nonce": base64.b64encode(sealed.nonce).decode("ascii"),
    }


_host_hub_token_store_conforms: type[IWriteHubTokenRepository] = HostHubTokenStore
_carried_hub_token_store_conforms: type[IWriteCarriedHubTokenRepository] = HostHubTokenStore
_admitted_hub_token_conforms: type[IWriteAdmittedHubToken] = HostHubTokenStore
