"""Runner-scoped durable mismatched-binding recovery intents."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Literal, cast

from sqlalchemy import Connection, Exists

from blizzard.runner.environments.recovery import (
    BindingRecovery,
    BindingRelease,
    IRecoveryUnit,
    IWriteBindingRecoveryRepository,
)
from blizzard.runner.leases.closure import SHELL_QUARANTINED
from blizzard.runner.store.internal.base import recovery_unit_conn
from blizzard.runner.store.schema import (
    binding_recoveries,
    binding_recovery_completions,
    binding_release_completions,
    binding_release_intents,
    lease_closures,
)
from blizzard.runner.store.scoped import RunnerStoreConnections


class BindingRecoveryStore:
    def __init__(self, store: RunnerStoreConnections) -> None:
        self._store = store

    def quarantined_chunks(self) -> set[str]:
        stmt = self._store.select(lease_closures, lease_closures.c.chunk_id).where(
            lease_closures.c.reason == SHELL_QUARANTINED
        )
        return {row.chunk_id for row in self._store.all(stmt)}

    def pending_intent_chunks(self) -> set[str]:
        """A single key projection for both journals; only replay needs the full JSON bindings."""
        releases = self._store.select(binding_release_intents, binding_release_intents.c.chunk_id).where(
            ~self._release_completed()
        )
        recoveries = self._store.select(binding_recoveries, binding_recoveries.c.chunk_id).where(
            ~self._recovery_completed()
        )
        with self._store.connect() as conn:
            return {row.chunk_id for row in conn.execute(releases.union_all(recoveries))}

    def _release_completed(self) -> Exists:
        return self._store.exists(
            binding_release_completions,
            binding_release_completions.c.chunk_id == binding_release_intents.c.chunk_id,
            binding_release_completions.c.attempt_id == binding_release_intents.c.attempt_id,
            binding_release_completions.c.route_id == binding_release_intents.c.route_id,
            binding_release_completions.c.epoch == binding_release_intents.c.epoch,
        )

    def pending_binding_releases(self) -> list[BindingRelease]:
        rows = self._store.all(
            self._store.select(binding_release_intents)
            .where(~self._release_completed())
            .order_by(binding_release_intents.c.chunk_id, binding_release_intents.c.attempt_id)
        )
        return [
            BindingRelease(
                chunk_id=row.chunk_id,
                route_id=row.route_id,
                epoch=row.epoch,
                workspace_id=row.workspace_id,
                environment_ids=tuple(json.loads(row.environment_ids)),
                binding_ids=tuple(json.loads(row.binding_ids)),
                kind=cast(Literal["throttled", "incomplete-binding"], row.kind),
                attempt_id=row.attempt_id,
            )
            for row in rows
        ]

    def record_binding_release(self, release: BindingRelease, *, recorded_at: datetime, unit: IRecoveryUnit) -> bool:
        conn = recovery_unit_conn(self._store, unit)
        existing = self._store.select(binding_release_intents).where(
            binding_release_intents.c.chunk_id == release.chunk_id,
            binding_release_intents.c.attempt_id == release.attempt_id,
        )
        if conn.execute(existing).first() is not None:
            return False
        conn.execute(
            self._store.insert(binding_release_intents).values(
                chunk_id=release.chunk_id,
                attempt_id=release.attempt_id,
                route_id=release.route_id,
                epoch=release.epoch,
                workspace_id=release.workspace_id,
                environment_ids=json.dumps(release.environment_ids),
                binding_ids=json.dumps(release.binding_ids),
                kind=release.kind,
                recorded_at=recorded_at,
            )
        )
        return True

    def complete_binding_release(
        self,
        *,
        chunk_id: str,
        route_id: str,
        epoch: int,
        completed_at: datetime,
        attempt_id: str = "",
        unit: IRecoveryUnit | None = None,
    ) -> None:
        if unit is not None:
            self._complete_binding_release(
                recovery_unit_conn(self._store, unit),
                chunk_id=chunk_id,
                route_id=route_id,
                epoch=epoch,
                completed_at=completed_at,
                attempt_id=attempt_id,
            )
            return
        with self._store.begin() as conn:
            self._complete_binding_release(
                conn,
                chunk_id=chunk_id,
                route_id=route_id,
                epoch=epoch,
                completed_at=completed_at,
                attempt_id=attempt_id,
            )

    def _complete_binding_release(
        self, conn: Connection, *, chunk_id: str, route_id: str, epoch: int, completed_at: datetime, attempt_id: str
    ) -> None:
        locked = conn.execute(
            self._store.update(binding_release_intents)
            .where(
                binding_release_intents.c.chunk_id == chunk_id,
                binding_release_intents.c.attempt_id == attempt_id,
                binding_release_intents.c.route_id == route_id,
                binding_release_intents.c.epoch == epoch,
            )
            .values(route_id=binding_release_intents.c.route_id)
        )
        if not locked.rowcount:
            return
        closed = self._store.select(binding_release_completions).where(
            binding_release_completions.c.chunk_id == chunk_id,
            binding_release_completions.c.attempt_id == attempt_id,
            binding_release_completions.c.route_id == route_id,
            binding_release_completions.c.epoch == epoch,
        )
        if conn.execute(closed).first() is None:
            conn.execute(
                self._store.insert(binding_release_completions).values(
                    chunk_id=chunk_id,
                    attempt_id=attempt_id,
                    route_id=route_id,
                    epoch=epoch,
                    completed_at=completed_at,
                )
            )

    def _recovery_completed(self) -> Exists:
        return self._store.exists(
            binding_recovery_completions,
            binding_recovery_completions.c.chunk_id == binding_recoveries.c.chunk_id,
            binding_recovery_completions.c.attempt_id == binding_recoveries.c.attempt_id,
            binding_recovery_completions.c.lease_id == binding_recoveries.c.lease_id,
            binding_recovery_completions.c.route_id == binding_recoveries.c.route_id,
        )

    def pending_binding_recoveries(self) -> list[BindingRecovery]:
        rows = self._store.all(
            self._store.select(binding_recoveries)
            .where(~self._recovery_completed())
            .order_by(binding_recoveries.c.chunk_id, binding_recoveries.c.lease_id)
        )
        return [
            BindingRecovery(
                chunk_id=row.chunk_id,
                lease_id=row.lease_id,
                route_id=row.route_id,
                epoch=row.epoch,
                workspace_id=row.workspace_id,
                environment_ids=tuple(json.loads(row.environment_ids)),
                binding_ids=tuple(json.loads(row.binding_ids)),
                attempt_id=row.attempt_id,
            )
            for row in rows
        ]

    def record_binding_recovery(
        self, recovery: BindingRecovery, *, recorded_at: datetime, unit: IRecoveryUnit | None = None
    ) -> None:
        stmt = self._store.insert(binding_recoveries).values(
            chunk_id=recovery.chunk_id,
            attempt_id=recovery.attempt_id,
            lease_id=recovery.lease_id,
            route_id=recovery.route_id,
            epoch=recovery.epoch,
            workspace_id=recovery.workspace_id,
            environment_ids=json.dumps(recovery.environment_ids),
            binding_ids=json.dumps(recovery.binding_ids),
            recorded_at=recorded_at,
        )
        if unit is not None:
            recovery_unit_conn(self._store, unit, recovery.lease_id).execute(stmt)
        else:
            with self._store.begin() as conn:
                conn.execute(stmt)

    def complete_binding_recovery(
        self, *, chunk_id: str, lease_id: str, route_id: str, completed_at: datetime, attempt_id: str = ""
    ) -> None:
        with self._store.begin() as conn:
            # Lock the immutable intent row before checking its closer, serializing concurrent completions.
            locked = conn.execute(
                self._store.update(binding_recoveries)
                .where(
                    binding_recoveries.c.chunk_id == chunk_id,
                    binding_recoveries.c.attempt_id == attempt_id,
                    binding_recoveries.c.lease_id == lease_id,
                    binding_recoveries.c.route_id == route_id,
                )
                .values(route_id=binding_recoveries.c.route_id)
            )
            if not locked.rowcount:
                return
            closed = self._store.select(binding_recovery_completions).where(
                binding_recovery_completions.c.chunk_id == chunk_id,
                binding_recovery_completions.c.attempt_id == attempt_id,
                binding_recovery_completions.c.lease_id == lease_id,
            )
            if conn.execute(closed).first() is None:
                conn.execute(
                    self._store.insert(binding_recovery_completions).values(
                        chunk_id=chunk_id,
                        attempt_id=attempt_id,
                        lease_id=lease_id,
                        route_id=route_id,
                        completed_at=completed_at,
                    )
                )


_conforms: type[IWriteBindingRecoveryRepository] = BindingRecoveryStore
