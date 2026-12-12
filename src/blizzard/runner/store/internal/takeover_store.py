"""SQLAlchemy adapter for the takeover repository seam (package-private)."""

from __future__ import annotations

from collections.abc import Generator, Iterable
from contextlib import contextmanager
from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, Connection, Row, Select, and_, or_

from blizzard.foundation.fact_kinds import LEASE_MINTED
from blizzard.foundation.logging import get_logger
from blizzard.foundation.store.batching import id_batches
from blizzard.runner.harness.identity import SessionReference
from blizzard.runner.leases.chunk_hold import ChunkHoldFacts, ITakeoverUnit
from blizzard.runner.leases.closure import ESCALATION_REASONS, SHELL_QUARANTINED
from blizzard.runner.leases.model import Lease
from blizzard.runner.lifecycle.takeover import IWriteTakeoverRepository, OpenTakeover, TakeoverOpenScope
from blizzard.runner.store.internal.base import (
    HELD_BINDING,
    LIVE_ESCALATION,
    UNCONSUMED_REQUEUE,
    UNRESOLVED_ESCALATION,
    TakeoverUnit,
    Unclosed,
    insert_outbox_row,
    lease_select,
    lock_identity_row,
    pending_recovery,
    pending_release,
    row_to_lease,
    takeover_unit_conn,
)
from blizzard.runner.store.schema import (
    asks,
    binding_recoveries,
    binding_release_intents,
    env_bindings,
    lease_closures,
    lease_tokens,
    leases,
    outbound_buffer,
    park_facts,
    requeues,
    takeover_ends,
    takeover_entries,
    takeovers,
)
from blizzard.runner.store.scoped import RunnerStoreConnections

_log = get_logger("blizzard.runner.store")

_OPEN_TAKEOVER = Unclosed(takeovers.c.takeover_id, takeover_ends.c.takeover_id)


class TakeoverStore:
    """Read-write takeover adapter over the runner store engine."""

    def __init__(self, store: RunnerStoreConnections) -> None:
        self._store = store

    def lease_for_open_takeover(self, lease_id: str) -> Lease | None:
        stmt = (
            lease_select(self._store)
            .join(takeovers, takeovers.c.lease_id == leases.c.lease_id)
            .where(*self._store.key_predicates(takeovers))
            .where(leases.c.lease_id == lease_id)
            .where(_OPEN_TAKEOVER.clause(self._store))
        )
        rows = self._store.all(stmt)
        return row_to_lease(rows[0]) if rows else None

    @contextmanager
    def locked_takeover(self) -> Generator[ITakeoverUnit, None, None]:
        # The runner's identity row is locked as the first statement: the first write takes SQLite's writer lock, and
        # Postgres queues every takeover open of this runner on the same row (``bzh:store-exclusive-write``).
        with self._store.begin() as conn:
            lock_identity_row(conn, self._store)
            yield TakeoverUnit(conn, self._store)

    def hold_facts(self, chunk_id: str, *, unit: ITakeoverUnit) -> ChunkHoldFacts:
        conn = takeover_unit_conn(self._store, unit)
        active = self._active_lease_on(conn, chunk_id)
        escalations = self._store.select(
            lease_closures.join(leases, leases.c.lease_id == lease_closures.c.lease_id), lease_closures.c.lease_id
        ).where(
            lease_closures.c.chunk_id == chunk_id,
            lease_closures.c.reason.in_(sorted(ESCALATION_REASONS)),
            LIVE_ESCALATION.clause(self._store),
            UNRESOLVED_ESCALATION.clause(self._store),
        )
        held = self._store.select(env_bindings).where(
            env_bindings.c.chunk_id == chunk_id, HELD_BINDING.clause(self._store)
        )
        quarantined = self._store.select(lease_closures).where(
            lease_closures.c.chunk_id == chunk_id, lease_closures.c.reason == SHELL_QUARANTINED
        )
        return ChunkHoldFacts(
            takeover_open=bool(self._open_takeovers_on(conn, [chunk_id])),
            recovery_pending=self._recovery_pending_on(conn, chunk_id),
            active_lease=active,
            requeue_pending=self._requeue_pending_on(conn, chunk_id),
            escalation_lease_ids=frozenset(str(r.lease_id) for r in conn.execute(escalations)),
            binding_held=conn.execute(held).first() is not None,
            ask_unparked=active is not None and self._ask_unparked_on(conn, active.lease_id),
            shell_quarantined=conn.execute(quarantined).first() is not None,
        )

    def _recovery_pending_on(self, conn: Connection, chunk_id: str) -> bool:
        recovery = self._store.select(binding_recoveries).where(
            binding_recoveries.c.chunk_id == chunk_id, pending_recovery(self._store)
        )
        release = self._store.select(binding_release_intents).where(
            binding_release_intents.c.chunk_id == chunk_id, pending_release(self._store)
        )
        return any(conn.execute(stmt).first() is not None for stmt in (recovery, release))

    def _requeue_pending_on(self, conn: Connection, chunk_id: str) -> bool:
        stmt = self._store.select(requeues).where(
            requeues.c.chunk_id == chunk_id, UNCONSUMED_REQUEUE.clause(self._store)
        )
        return conn.execute(stmt).first() is not None

    def _active_lease_on(self, conn: Connection, chunk_id: str) -> Lease | None:
        stmt = (
            lease_select(self._store)
            .where(
                leases.c.chunk_id == chunk_id,
                Unclosed(leases.c.lease_id, lease_closures.c.lease_id).clause(self._store),
            )
            .order_by(leases.c.created_at.desc())
            .limit(1)
        )
        row = conn.execute(stmt).first()
        return row_to_lease(row) if row is not None else None

    def _ask_unparked_on(self, conn: Connection, lease_id: str) -> bool:
        latest = conn.execute(
            self._store.select(asks).where(asks.c.lease_id == lease_id).order_by(asks.c.id.desc()).limit(1)
        ).first()
        if latest is None:
            return False
        parked = self._store.select(park_facts).where(park_facts.c.question_id == latest.question_id)
        return conn.execute(parked).first() is None

    def takeover_scope_current(self, scope: TakeoverOpenScope, *, unit: ITakeoverUnit) -> bool:
        conn = takeover_unit_conn(self._store, unit)
        if self._requeue_pending_on(conn, scope.chunk_id):
            return False
        binding_stmt = (
            self._store.select(env_bindings)
            .where(env_bindings.c.chunk_id == scope.chunk_id, HELD_BINDING.clause(self._store))
            .order_by(env_bindings.c.id)
        )
        from blizzard.runner.environments.repository import EnvBinding

        rows = list(conn.execute(binding_stmt))
        if scope.binding_ids is None or tuple(sorted(int(row.id) for row in rows)) != tuple(sorted(scope.binding_ids)):
            return False
        bindings = [
            EnvBinding(
                chunk_id=str(row.chunk_id),
                environment_id=str(row.environment_id),
                workdir=str(row.workdir),
                bound_at=row.bound_at,
                workspace_id=row.workspace_id,
                project_id=row.project_id,
            )
            for row in rows
        ]
        active = self._active_lease_on(conn, scope.chunk_id)
        return bindings == scope.bindings and active == scope.active_lease

    def open_takeover_for_chunk(self, chunk_id: str, *, unit: ITakeoverUnit | None = None) -> OpenTakeover | None:
        if unit is None:
            return self.open_takeovers_for([chunk_id]).get(chunk_id)
        return self._open_takeovers_on(takeover_unit_conn(self._store, unit), [chunk_id]).get(chunk_id)

    def open_takeovers_for(self, chunk_ids: Iterable[str]) -> dict[str, OpenTakeover]:
        keys = sorted(set(chunk_ids))
        if not keys:
            return {}
        with self._store.connect() as conn:
            return self._open_takeovers_on(conn, keys)

    def _open_takeovers_on(self, conn: Connection, chunk_ids: Iterable[str]) -> dict[str, OpenTakeover]:
        st = self._store
        result: dict[str, OpenTakeover] = {}
        for batch in id_batches(sorted(set(chunk_ids))):
            stmt = (
                self._takeover_select(st)
                .where(takeovers.c.chunk_id.in_(batch))
                .where(_OPEN_TAKEOVER.clause(st))
                .where(~self._newer_open_takeover(st))
            )
            for r in conn.execute(stmt):
                result[str(r.chunk_id)] = self._row_to_takeover(r)
        return result

    def takeover_recorded(self, chunk_id: str, takeover_id: str) -> bool:
        stmt = self._store.select(takeovers, takeovers.c.takeover_id).where(
            takeovers.c.chunk_id == chunk_id, takeovers.c.takeover_id == takeover_id
        )
        return bool(self._store.all(stmt))

    def open_takeover_chunk_ids(self) -> set[str]:
        stmt = self._store.select(takeovers, takeovers.c.chunk_id).where(_OPEN_TAKEOVER.clause(self._store)).distinct()
        return {str(r.chunk_id) for r in self._store.all(stmt)}

    def open_takeovers(self) -> list[OpenTakeover]:
        stmt = (
            self._takeover_select(self._store)
            .where(_OPEN_TAKEOVER.clause(self._store))
            .order_by(takeovers.c.opened_at.desc())
        )
        return [self._row_to_takeover(r) for r in self._store.all(stmt)]

    def record_takeover(
        self,
        *,
        unit: ITakeoverUnit,
        takeover_id: str,
        chunk_id: str,
        lease_id: str | None,
        workdir: str,
        fence_epoch: int | None,
        opened_at: datetime,
        session: SessionReference,
        hold_epoch: int | None = None,
        fence_payload: str | None = None,
        lease_token_hash: str | None = None,
        entered_at: datetime | None = None,
    ) -> int | None:
        # The whole decision commits together or not at all with the unit: the takeover, its fence fact, the
        # re-minted token and — when nothing is left to kill — the entry itself.
        seq: int | None = None
        conn = takeover_unit_conn(self._store, unit)
        conn.execute(
            self._store.insert(takeovers).values(
                takeover_id=takeover_id,
                chunk_id=chunk_id,
                lease_id=lease_id,
                session_id=session.session_id,
                harness_id=session.harness_id,
                workdir=workdir,
                fence_epoch=fence_epoch,
                hold_epoch=hold_epoch,
                opened_at=opened_at,
            )
        )
        if fence_payload is not None:
            seq = insert_outbox_row(
                self._store,
                conn,
                outbound_buffer,
                kind=LEASE_MINTED,
                chunk_id=chunk_id,
                lease_id=None,
                payload=fence_payload,
                created_at=opened_at,
            )
        if lease_token_hash is not None and lease_id is not None:
            conn.execute(self._store.delete(lease_tokens).where(lease_tokens.c.lease_id == lease_id))
            conn.execute(
                self._store.insert(lease_tokens).values(
                    lease_id=lease_id, token_hash=lease_token_hash, minted_at=opened_at
                )
            )
        if entered_at is not None:
            conn.execute(self._store.insert(takeover_entries).values(takeover_id=takeover_id, entered_at=entered_at))
        _log.info("takeover opened", takeover_id=takeover_id, chunk_id=chunk_id, lease_id=lease_id, forced=fence_epoch)
        return seq

    def record_takeover_entry(self, *, takeover_id: str, entered_at: datetime) -> None:
        # Idempotent: an entry already recorded is the desired state.
        with self._store.begin() as conn:
            held = conn.execute(
                self._store.select(takeover_entries, takeover_entries.c.takeover_id).where(
                    takeover_entries.c.takeover_id == takeover_id
                )
            ).first()
            if held is None:
                conn.execute(
                    self._store.insert(takeover_entries).values(takeover_id=takeover_id, entered_at=entered_at)
                )
        _log.info("takeover entered", takeover_id=takeover_id)

    def record_takeover_end(self, *, takeover_id: str, ended_at: datetime) -> None:
        with self._store.begin() as conn:
            conn.execute(self._store.insert(takeover_ends).values(takeover_id=takeover_id, ended_at=ended_at))
        _log.info("takeover ended", takeover_id=takeover_id)

    @staticmethod
    def _newer_open_takeover(store: RunnerStoreConnections) -> ColumnElement[bool]:
        """``EXISTS`` a later open takeover of the outer row's chunk — negated, it keeps each chunk's
        newest open takeover in SQL (``bzh:newest-per-key-read``), ``opened_at`` then ``takeover_id``."""
        rival = takeovers.alias("newer_takeover")
        later = or_(
            rival.c.opened_at > takeovers.c.opened_at,
            and_(rival.c.opened_at == takeovers.c.opened_at, rival.c.takeover_id > takeovers.c.takeover_id),
        )
        still_open = rival.c.takeover_id.not_in(store.select(takeover_ends, takeover_ends.c.takeover_id))
        return store.exists(rival, rival.c.chunk_id == takeovers.c.chunk_id, later, still_open)

    @staticmethod
    def _takeover_select(store: RunnerStoreConnections) -> Select[Any]:
        # The reference lease's own epoch rides along, so the takeover's hold is scoped to it.
        return store.select(
            store.scope_join(
                store.scope_join(takeovers, leases, leases.c.lease_id == takeovers.c.lease_id, isouter=True),
                takeover_entries,
                takeover_entries.c.takeover_id == takeovers.c.takeover_id,
                isouter=True,
            ),
            takeovers,
            leases.c.epoch.label("reference_epoch"),
            takeover_entries.c.entered_at.label("entered_at"),
        )

    @staticmethod
    def _row_to_takeover(r: Row[Any]) -> OpenTakeover:
        return OpenTakeover(
            takeover_id=str(r.takeover_id),
            chunk_id=str(r.chunk_id),
            lease_id=str(r.lease_id) if r.lease_id is not None else None,
            session_id=str(r.session_id) if r.session_id is not None else None,
            workdir=str(r.workdir),
            fence_epoch=int(r.fence_epoch) if r.fence_epoch is not None else None,
            opened_at=r.opened_at,
            harness_id=str(r.harness_id) if r.harness_id is not None else None,
            reference_epoch=int(r.reference_epoch) if r.reference_epoch is not None else None,
            hold_epoch=int(r.hold_epoch) if r.hold_epoch is not None else None,
            entered=r.entered_at is not None,
        )


_takeover_store_conforms: type[IWriteTakeoverRepository] = TakeoverStore
