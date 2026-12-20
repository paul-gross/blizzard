"""SQLAlchemy adapter for the runner-identity repository seam (package-private)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Connection

from winter_fleet.foundation.logging import get_logger
from winter_fleet.runner.hosting.ports import IWriteAdmittedIdentity
from winter_fleet.runner.hub.identity import (
    IRunnerIdentityStore,
    IWriteRunnerIdentityRepository,
    RunnerIdentity,
)
from winter_fleet.runner.store.internal.transactions import connection_for, connection_in
from winter_fleet.runner.store.schema import runner_identity
from winter_fleet.runner.store.scoped import RunnerAlreadyBound, RunnerStoreConnections, RunnerUnbound
from winter_fleet.runner.transactions import RunnerTransaction, runner_lock

#: The area whose tables this module writes, matched against each table's ``info["owner"]``.
AREA = "identity"

_log = get_logger("winter_fleet.runner.store")


class RunnerIdentityStore:
    """Read-write adapter over the runner store's single identity row."""

    def __init__(self, store: RunnerStoreConnections) -> None:
        self._store = store

    def runner_identity(self) -> RunnerIdentity | None:
        rows = self._store.all(
            self._store.select(
                runner_identity,
                runner_identity.c.runner_id,
                runner_identity.c.runner_name,
                runner_identity.c.registered_at,
                runner_identity.c.tenant_id,
                runner_identity.c.tenant_name,
            )
            .order_by(runner_identity.c.id.desc())
            .limit(1)
        )
        if not rows:
            return None
        r = rows[0]
        return RunnerIdentity(
            runner_id=str(r.runner_id),
            runner_name=str(r.runner_name),
            registered_at=r.registered_at,
            tenant_id=r.tenant_id,
            tenant_name=r.tenant_name,
        )

    def record_runner_identity(self, identity: RunnerIdentity, *, transaction: RunnerTransaction | None = None) -> None:
        self._bound(identity)
        if transaction is not None:
            self._write(connection_for(self._store, transaction, key=runner_lock(identity.runner_id)), identity)
        else:
            with self._store.begin() as conn:
                self._write(conn, identity)
        _log.debug(
            "runner identity recorded",
            runner_id=identity.runner_id,
            runner_name=identity.runner_name,
            tenant_id=identity.tenant_id,
        )

    def record_projects_answered(self, at: datetime, *, transaction: RunnerTransaction | None = None) -> None:
        with connection_in(self._store, transaction, "record_projects_answered", write=True) as conn:
            conn.execute(self._store.update(runner_identity).values(projects_answered_at=at))

    def _bound(self, identity: RunnerIdentity) -> None:
        bound = self._store.runner_id
        if bound is None:
            raise RunnerUnbound(runner_identity.name)
        if bound != identity.runner_id:
            raise RunnerAlreadyBound(bound, identity.runner_id)

    def _write(self, conn: Connection, identity: RunnerIdentity) -> None:
        """The bound runner's row, updated in place when held — so the served-projects answer's marker on it stays —
        on ``conn``'s open transaction."""
        values = {
            "runner_name": identity.runner_name,
            "registered_at": identity.registered_at,
            "tenant_id": identity.tenant_id,
            "tenant_name": identity.tenant_name,
        }
        if not conn.execute(self._store.update(runner_identity).values(**values)).rowcount:
            conn.execute(self._store.insert(runner_identity).values(**values))


_runner_identity_store_conforms: type[IWriteRunnerIdentityRepository] = RunnerIdentityStore

_runner_identity_bundle_conforms: type[IRunnerIdentityStore] = RunnerIdentityStore

_admitted_identity_conforms: type[IWriteAdmittedIdentity] = RunnerIdentityStore
