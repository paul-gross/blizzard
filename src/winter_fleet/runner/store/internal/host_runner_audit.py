"""The runner audit: reads that span every runner's rows at once (package-private).

The invariant checker asserts what holds across the whole store — including rows of a runner it does not register —
and ``init`` asks which runners a store's identity rows name before any runner is configured. Neither can carry a runner
equality, so this is the statements' home deliberately unscoped by runner: its connection is exempt from the runner
statement guard. So is a workspace's pool, which every runner of the host draws from: what any of them holds in it is
read here."""

from __future__ import annotations

import json
from collections.abc import Generator
from contextlib import contextmanager

import sqlalchemy as sa
from sqlalchemy import Connection

from winter_fleet.runner.environments.repository import EnvBinding, HostEnvBinding
from winter_fleet.runner.hosting.names import RecordedName
from winter_fleet.runner.store.internal.transactions import connection_in
from winter_fleet.runner.store.schema import (
    binding_releases,
    env_bindings,
    hosted_runners,
    runner_identity,
    runner_setting_entries,
)
from winter_fleet.runner.store.scoped import RUNNER_COLUMN, RUNNER_UNSCOPED_OPTION, RunnerStoreConnections
from winter_fleet.runner.transactions import RunnerReadTransaction


class RunnerAudit:
    """Unscoped read connections over the runner store."""

    def __init__(self, store: RunnerStoreConnections) -> None:
        self._store = store

    def connect(self) -> Connection:
        """A connection every statement on which is exempt from the runner guard; close it (``with``) when done."""
        return self._store.connect().execution_options(**{RUNNER_UNSCOPED_OPTION: True})

    @contextmanager
    def read_transaction(self) -> Generator[Connection, None, None]:
        """Like :meth:`connect`, inside one read transaction: every statement on it sees the store as of one moment."""
        with self._store.read_transaction() as conn:
            yield conn.execution_options(**{RUNNER_UNSCOPED_OPTION: True})

    def named_runners(self, *, transaction: RunnerReadTransaction | None = None) -> tuple[str, ...]:
        """The ids of the runners the store's identity rows name, oldest first, read in ``transaction`` when given."""
        statement = (
            sa.select(runner_identity.c.runner_id)
            .order_by(runner_identity.c.id)
            .execution_options(**{RUNNER_UNSCOPED_OPTION: True})
        )
        with connection_in(self._store, transaction, "named_runners") as conn:
            rows = conn.execute(statement).all()
        return tuple(str(row.runner_id) for row in rows)

    def recorded_names(self) -> dict[str, RecordedName]:
        entries = runner_setting_entries
        with self.read_transaction() as conn:
            rows = {
                str(row.runner_id): str(row.runner_name)
                for row in conn.execute(sa.select(runner_identity.c.runner_id, runner_identity.c.runner_name))
            }
            stored: dict[str, str] = {}
            for row in conn.execute(
                sa.select(entries.c.runner_id, entries.c.value).where(
                    entries.c.key == "name", entries.c.value.is_not(None)
                )
            ):
                value = json.loads(row.value)
                if isinstance(value, str):
                    stored[str(row.runner_id)] = value
        return {
            runner_id: RecordedName(stored.get(runner_id), rows.get(runner_id))
            for runner_id in rows.keys() | stored.keys()
        }

    def unhosted_runners(self) -> tuple[str, ...]:
        """The runners an identity row names and no hosted row accounts for, once the store hosts any runner; none on
        a store hosting no runner yet."""
        with self.read_transaction() as conn:
            if not conn.execute(sa.select(sa.func.count()).select_from(hosted_runners)).scalar_one():
                return ()
            identity = runner_identity.c.runner_id
            rows = conn.execute(
                sa.select(identity).where(identity.not_in(sa.select(hosted_runners.c.runner_id))).order_by(identity)
            ).all()
        return tuple(str(row.runner_id) for row in rows)

    def held_workspace_bindings(self, workspace_id: str) -> list[EnvBinding]:
        """Every runner's held bindings in ``workspace_id``'s pool, plus every held binding naming no workspace — a
        row of unknown workspace may be in any pool, so it only ever shrinks one. Oldest first."""
        return [row.binding for row in self.held_workspace_bindings_with_runner(workspace_id)]

    def held_workspace_bindings_with_runner(self, workspace_id: str) -> list[HostEnvBinding]:
        """The same host-wide held set, retaining each binding's owning runner."""
        released = (
            sa.select(binding_releases.c.id)
            .where(binding_releases.c[RUNNER_COLUMN] == env_bindings.c[RUNNER_COLUMN])
            .where(binding_releases.c.chunk_id == env_bindings.c.chunk_id)
            .where(binding_releases.c.environment_id == env_bindings.c.environment_id)
            .where(binding_releases.c.seq > env_bindings.c.seq)
            .exists()
        )
        stmt = (
            sa.select(env_bindings)
            .where(~released)
            .where(sa.or_(env_bindings.c.workspace_id == workspace_id, env_bindings.c.workspace_id.is_(None)))
            .order_by(env_bindings.c.bound_at, env_bindings.c.id)
        )
        with self.connect() as conn:
            rows = conn.execute(stmt).all()
        return [
            HostEnvBinding(
                runner_id=str(r.runner_id),
                binding=EnvBinding(
                    chunk_id=str(r.chunk_id),
                    environment_id=str(r.environment_id),
                    workdir=str(r.workdir),
                    bound_at=r.bound_at,
                    workspace_id=r.workspace_id,
                    project_id=r.project_id,
                ),
            )
            for r in rows
        ]
