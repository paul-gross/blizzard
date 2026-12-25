"""SQLAlchemy adapter for the environment-binding repository seam (package-private)."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import Row, Subquery, bindparam, func, or_

from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.store.batching import id_batches
from winter_fleet.runner.environments.provider import AcquiredEnvironment, WorktreeTarget
from winter_fleet.runner.environments.repository import (
    BindingCompletion,
    EnvBinding,
    IdentifiedBinding,
    IncompleteBinding,
    IWriteEnvironmentRepository,
    OpenLeaseHold,
)
from winter_fleet.runner.store.internal.base import HELD_BINDING, Unclosed, insert_fact_row
from winter_fleet.runner.store.internal.transactions import connection_in, read_in
from winter_fleet.runner.store.schema import binding_releases, binding_targets, env_bindings, lease_closures, leases
from winter_fleet.runner.store.scoped import RunnerStoreConnections
from winter_fleet.runner.transactions import RunnerReadTransaction

#: The area whose tables this module writes, matched against each table's ``info["owner"]``.
AREA = "environments"

_log = get_logger("winter_fleet.runner.store")


class EnvironmentStore:
    """Read-write environment-binding adapter over the runner store engine."""

    def __init__(self, store: RunnerStoreConnections) -> None:
        self._store = store

    def held_binding_ids(self, chunk_id: str) -> tuple[int, ...]:
        stmt = (
            self._store.select(env_bindings, env_bindings.c.id)
            .where(env_bindings.c.chunk_id == chunk_id, HELD_BINDING.clause(self._store))
            .order_by(env_bindings.c.id)
        )
        return tuple(int(row.id) for row in self._store.all(stmt))

    def identified_held_bindings(
        self, chunk_id: str, *, transaction: RunnerReadTransaction | None = None
    ) -> tuple[IdentifiedBinding, ...]:
        stmt = (
            self._store.select(env_bindings)
            .where(env_bindings.c.chunk_id == chunk_id, HELD_BINDING.clause(self._store))
            .order_by(env_bindings.c.id)
        )
        with connection_in(self._store, transaction, "identified_held_bindings") as conn:
            rows = conn.execute(stmt).all()
        return tuple(IdentifiedBinding(int(row.id), self._row_to_binding(row)) for row in rows)

    def identified_held_bindings_for(self, chunk_ids: Iterable[str]) -> dict[str, tuple[IdentifiedBinding, ...]]:
        held: dict[str, list[IdentifiedBinding]] = {}
        with self._store.connect() as conn:
            for batch in id_batches(sorted(set(chunk_ids))):
                stmt = (
                    self._store.select(env_bindings)
                    .where(env_bindings.c.chunk_id.in_(batch), HELD_BINDING.clause(self._store))
                    .order_by(env_bindings.c.id)
                )
                for row in conn.execute(stmt):
                    held.setdefault(str(row.chunk_id), []).append(
                        IdentifiedBinding(int(row.id), self._row_to_binding(row))
                    )
        return {chunk_id: tuple(rows) for chunk_id, rows in held.items()}

    def held_environment_ids(self) -> list[str]:
        stmt = (
            self._store.select(env_bindings, env_bindings.c.environment_id)
            .where(HELD_BINDING.clause(self._store))
            .distinct()
        )
        return [str(r.environment_id) for r in self._store.all(stmt)]

    def bindings_for_chunk(self, chunk_id: str) -> list[EnvBinding]:
        stmt = (
            self._store.select(env_bindings)
            .where(env_bindings.c.chunk_id == chunk_id)
            .where(HELD_BINDING.clause(self._store))
            .order_by(env_bindings.c.bound_at)
        )
        return [self._row_to_binding(r) for r in self._store.all(stmt)]

    def newest_binding_for_chunk(self, chunk_id: str) -> EnvBinding | None:
        stmt = (
            self._store.select(env_bindings)
            .where(env_bindings.c.chunk_id == chunk_id)
            .order_by(env_bindings.c.id.desc())
            .limit(1)
        )
        rows = self._store.all(stmt)
        return self._row_to_binding(rows[0]) if rows else None

    def held_bindings_for(self, chunk_ids: Iterable[str]) -> dict[str, list[EnvBinding]]:
        keys = sorted(set(chunk_ids))
        held: dict[str, list[EnvBinding]] = {}
        with self._store.connect() as conn:
            for batch in id_batches(keys):
                stmt = (
                    self._store.select(env_bindings)
                    .where(env_bindings.c.chunk_id.in_(batch))
                    .where(HELD_BINDING.clause(self._store))
                    .order_by(env_bindings.c.bound_at)
                )
                for r in conn.execute(stmt):
                    held.setdefault(str(r.chunk_id), []).append(self._row_to_binding(r))
        return held

    def newest_bindings_for(self, chunk_ids: Iterable[str]) -> dict[str, EnvBinding]:
        keys = sorted(set(chunk_ids))
        newest: dict[str, EnvBinding] = {}
        with self._store.connect() as conn:
            for batch in id_batches(keys):
                newest_ids = self._newest_ids(batch, project_bearing=False)
                stmt = self._store.select(env_bindings).join(newest_ids, env_bindings.c.id == newest_ids.c.id)
                for r in conn.execute(stmt):
                    newest[str(r.chunk_id)] = self._row_to_binding(r)
        return newest

    def chunk_project_ids(
        self, chunk_ids: Sequence[str], *, transaction: RunnerReadTransaction | None = None
    ) -> dict[str, str]:
        keys = sorted(set(chunk_ids))
        projects: dict[str, str] = {}
        with read_in(self._store, transaction, "chunk_project_ids") as conn:
            for batch in id_batches(keys):
                newest = self._newest_ids(batch, project_bearing=True)
                stmt = self._store.select(env_bindings, env_bindings.c.chunk_id, env_bindings.c.project_id).join(
                    newest, env_bindings.c.id == newest.c.id
                )
                for r in conn.execute(stmt):
                    projects[str(r.chunk_id)] = str(r.project_id)
        return projects

    def _newest_ids(self, chunk_ids: Sequence[str], *, project_bearing: bool) -> Subquery:
        """Each of ``chunk_ids``'s newest binding id — among those naming a project when ``project_bearing``,
        so a newer project-less binding never hides an older project-bearing one."""
        stmt = (
            self._store.select(env_bindings, func.max(env_bindings.c.id).label("id"))
            .where(env_bindings.c.chunk_id.in_(chunk_ids))
            .group_by(env_bindings.c.chunk_id)
        )
        if project_bearing:
            stmt = stmt.where(env_bindings.c.project_id.is_not(None))
        return stmt.subquery()

    def live_tenure_chunk_ids(self) -> list[str]:
        stmt = (
            self._store.select(env_bindings, env_bindings.c.chunk_id).where(HELD_BINDING.clause(self._store)).distinct()
        )
        return [str(r.chunk_id) for r in self._store.all(stmt)]

    def held_bindings(self, *, transaction: RunnerReadTransaction | None = None) -> list[EnvBinding]:
        stmt = (
            self._store.select(env_bindings).where(HELD_BINDING.clause(self._store)).order_by(env_bindings.c.bound_at)
        )
        with connection_in(self._store, transaction, "held_bindings") as conn:
            return [self._row_to_binding(r) for r in conn.execute(stmt)]

    def record_binding(
        self,
        *,
        chunk_id: str,
        environment_id: str,
        workdir: str,
        bound_at: datetime,
        workspace_id: str | None = None,
        project_id: str | None = None,
        targets: Sequence[WorktreeTarget] = (),
    ) -> None:
        self.record_bindings(
            chunk_id=chunk_id,
            environments=[AcquiredEnvironment(environment_id=environment_id, workdir=workdir)],
            bound_at=bound_at,
            workspace_id=workspace_id,
            project_id=project_id,
            targets=targets,
        )

    def record_bindings(
        self,
        *,
        chunk_id: str,
        environments: Sequence[AcquiredEnvironment],
        bound_at: datetime,
        workspace_id: str | None = None,
        project_id: str | None = None,
        targets: Sequence[WorktreeTarget] = (),
    ) -> None:
        with self._store.begin() as conn:
            for environment in environments:
                self._insert_binding(conn, chunk_id, environment, bound_at, workspace_id, project_id, targets)
        for environment in environments:
            _log.info(
                "env bound", chunk_id=chunk_id, environment_id=environment.environment_id, workdir=environment.workdir
            )

    def _insert_binding(
        self,
        conn: Any,
        chunk_id: str,
        environment: AcquiredEnvironment,
        bound_at: datetime,
        workspace_id: str | None,
        project_id: str | None,
        targets: Sequence[WorktreeTarget],
    ) -> None:
        seq = insert_fact_row(
            self._store,
            conn,
            env_bindings,
            chunk_id=chunk_id,
            environment_id=environment.environment_id,
            workdir=environment.workdir,
            bound_at=bound_at,
            workspace_id=workspace_id,
            project_id=project_id,
        )
        if targets:
            binding_id = conn.execute(
                self._store.select(env_bindings, env_bindings.c.id).where(env_bindings.c.seq == seq)
            ).scalar_one()
            conn.execute(
                self._store.insert_rows(
                    binding_targets,
                    [
                        {
                            "binding_id": binding_id,
                            "repository_id": target.repository_id,
                            "repository_slug": target.repository_slug,
                            "owner": target.owner,
                            "repo": target.repo,
                            "base_branch": target.base_branch,
                            "inherited": target.inherited,
                            "history": target.history,
                        }
                        for target in targets
                    ],
                )
            )

    def incomplete_held_bindings(self) -> list[IncompleteBinding]:
        stmt = (
            self._store.select(
                env_bindings,
                env_bindings.c.id,
                env_bindings.c.chunk_id,
                env_bindings.c.workdir,
                env_bindings.c.workspace_id,
                env_bindings.c.project_id,
            )
            .where(HELD_BINDING.clause(self._store))
            .where(or_(env_bindings.c.workspace_id.is_(None), env_bindings.c.project_id.is_(None)))
            .order_by(env_bindings.c.id)
        )
        return [
            IncompleteBinding(
                binding_id=int(r.id),
                chunk_id=str(r.chunk_id),
                workdir=str(r.workdir),
                workspace_id=r.workspace_id,
                project_id=r.project_id,
            )
            for r in self._store.all(stmt)
        ]

    def open_lease_holds(self) -> list[OpenLeaseHold]:
        open_chunks = self._store.select(leases, leases.c.chunk_id).where(
            Unclosed(leases.c.lease_id, lease_closures.c.lease_id).clause(self._store)
        )
        held = (
            self._store.select(
                env_bindings, env_bindings.c.chunk_id, env_bindings.c.workspace_id, env_bindings.c.project_id
            )
            .where(HELD_BINDING.clause(self._store))
            .where(env_bindings.c.chunk_id.in_(open_chunks))
            .order_by(env_bindings.c.id)
        )
        with self._store.connect() as conn:
            chunk_ids = list(dict.fromkeys(str(r.chunk_id) for r in conn.execute(open_chunks)))
            rows = list(conn.execute(held))
        holds = [
            OpenLeaseHold(chunk_id=str(r.chunk_id), held=True, workspace_id=r.workspace_id, project_id=r.project_id)
            for r in rows
        ]
        holding = {hold.chunk_id for hold in holds}
        return holds + [OpenLeaseHold(chunk_id=c, held=False) for c in chunk_ids if c not in holding]

    def held_targets(self, chunk_id: str) -> tuple[WorktreeTarget, ...]:
        newest = (
            self._store.select(env_bindings, func.max(env_bindings.c.id))
            .where(env_bindings.c.chunk_id == chunk_id)
            .where(HELD_BINDING.clause(self._store))
            .scalar_subquery()
        )
        stmt = (
            self._store.select(binding_targets)
            .where(binding_targets.c.binding_id == newest)
            .order_by(binding_targets.c.repository_slug)
        )
        return tuple(
            WorktreeTarget(
                repository_id=str(r.repository_id),
                repository_slug=str(r.repository_slug),
                owner=str(r.owner),
                repo=str(r.repo),
                base_branch=str(r.base_branch),
                inherited=bool(r.inherited),
                history=str(r.history),
            )
            for r in self._store.all(stmt)
        )

    def complete_bindings(self, completions: Sequence[BindingCompletion]) -> None:
        if not completions:
            return
        # One executemany over every row; COALESCE keeps a column already set — completion only fills a gap.
        stmt = (
            self._store.update(env_bindings)
            .where(env_bindings.c.id == bindparam("b_id"))
            .values(
                workspace_id=func.coalesce(env_bindings.c.workspace_id, bindparam("b_workspace_id")),
                project_id=func.coalesce(env_bindings.c.project_id, bindparam("b_project_id")),
            )
        )
        with self._store.begin() as conn:
            conn.execute(
                stmt,
                [
                    {"b_id": c.binding_id, "b_workspace_id": c.workspace_id, "b_project_id": c.project_id}
                    for c in completions
                ],
            )
        _log.info("held bindings completed", count=len(completions))

    def record_release(self, *, chunk_id: str, environment_id: str, released_at: datetime) -> None:
        with self._store.begin() as conn:
            floor = conn.execute(
                self._store.select(leases, func.max(leases.c.epoch)).where(leases.c.chunk_id == chunk_id)
            ).scalar_one()
            insert_fact_row(
                self._store,
                conn,
                binding_releases,
                chunk_id=chunk_id,
                environment_id=environment_id,
                released_at=released_at,
                lease_epoch_floor=floor,
            )
        _log.info("env released", chunk_id=chunk_id, environment_id=environment_id)

    @staticmethod
    def _row_to_binding(r: Row[Any]) -> EnvBinding:
        return EnvBinding(
            chunk_id=str(r.chunk_id),
            environment_id=str(r.environment_id),
            workdir=str(r.workdir),
            bound_at=r.bound_at,
            workspace_id=r.workspace_id,
            project_id=r.project_id,
        )


_environment_store_conforms: type[IWriteEnvironmentRepository] = EnvironmentStore
