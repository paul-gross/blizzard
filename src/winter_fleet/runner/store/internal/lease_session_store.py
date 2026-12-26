"""SQLAlchemy adapter for the lease-session repository seam (package-private).

Session-pool head, session-identity lookups, session-end, and preamble facts."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, func, or_
from sqlalchemy import join as sa_join

from winter_fleet.foundation.leases import LeaseClosureReason
from winter_fleet.foundation.logging import get_logger
from winter_fleet.runner.harness.fingerprint import PreambleFingerprint
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.leases.model import Lease, PoolHead
from winter_fleet.runner.leases.session import IWriteLeaseSessionRepository
from winter_fleet.runner.store.internal.base import lease_select, row_to_lease
from winter_fleet.runner.store.schema import (
    lease_closures,
    lease_context,
    lease_spawns,
    leases,
    session_ends,
    session_preamble_facts,
    usage_facts,
)
from winter_fleet.runner.store.scoped import RunnerStoreConnections

#: The area whose tables this module writes, matched against each table's ``info["owner"]``.
AREA = "leases"

_log = get_logger("winter_fleet.runner.store")


def _after_newest_release(store: RunnerStoreConnections, chunk_id: str) -> ColumnElement[Any]:
    """A lease created after the chunk's newest ``released`` closure — or any lease when none exists.

    A released attempt's session is discarded (detach, reassignment), so it is a read barrier on the
    session lookups: a row older than it is never resumed, and no older ``transitioned`` session
    surfaces in its place."""
    newest_release = (
        store.select(lease_closures, func.max(lease_closures.c.closed_at))
        .where(lease_closures.c.chunk_id == chunk_id)
        .where(lease_closures.c.reason == LeaseClosureReason.RELEASED)
        .scalar_subquery()
    )
    return or_(newest_release.is_(None), leases.c.created_at > newest_release)


class LeaseSessionStore:
    """Read-write session adapter over the runner store engine."""

    def __init__(self, store: RunnerStoreConnections) -> None:
        self._store = store

    # --- reads --------------------------------------------------------------

    def latest_session(self, chunk_id: str, node_name: str | None) -> SessionReference | None:
        stmt = (
            lease_select(self._store)
            .where(leases.c.chunk_id == chunk_id)
            .where(leases.c.session_id.is_not(None))
            .where(_after_newest_release(self._store, chunk_id))
        )
        if node_name is not None:
            stmt = stmt.where(lease_context.c.node_name == node_name)
        stmt = stmt.order_by(leases.c.created_at.desc(), leases.c.lease_id.desc()).limit(1)
        rows = self._store.all(stmt)
        if not rows:
            return None
        row = rows[0]
        if row.harness_id is None:
            raise ValueError(f"lease {row.lease_id} has session_id {row.session_id!r} but no recorded harness_id")
        return SessionReference(str(row.harness_id), str(row.session_id))

    def pool_head(self, chunk_id: str, session_name: str) -> PoolHead | None:
        """The newest session-bearing lease stamping ``session_name`` — the pool's head.

        Same ordering, session-bearing filter and release barrier as :meth:`latest_session`,
        keyed on the stamped pool name rather than the node name."""
        stmt = (
            lease_select(self._store)
            .where(leases.c.chunk_id == chunk_id)
            .where(leases.c.session_id.is_not(None))
            .where(lease_context.c.session_name == session_name)
            .where(_after_newest_release(self._store, chunk_id))
            .order_by(leases.c.created_at.desc(), leases.c.lease_id.desc())
            .limit(1)
        )
        rows = self._store.all(stmt)
        if not rows:
            return None
        row = rows[0]
        if row.harness_id is None:
            raise ValueError(f"lease {row.lease_id} has session_id {row.session_id!r} but no recorded harness_id")
        return PoolHead(
            session_id=str(row.session_id),
            harness_id=str(row.harness_id),
            lease_id=str(row.lease_id),
            resolved_model=row.resolved_model,
            resolved_effort=row.resolved_effort,
            acts_on_hub=bool(row.acts_on_hub),
        )

    def session_invocation_count(self, session: SessionReference) -> int:
        stmt = (
            self._store.select(sa_join(usage_facts, leases, leases.c.lease_id == usage_facts.c.lease_id), func.count())
            .where(leases.c.session_id == session.session_id)
            .where(leases.c.harness_id == session.harness_id)
        )
        rows = self._store.all(stmt)
        return int(rows[0][0]) if rows else 0

    def lease_for_session(self, session: SessionReference) -> Lease | None:
        """The newest lease that ran ``session_id`` — same ordering as `pool_head`."""
        stmt = (
            lease_select(self._store)
            .where(leases.c.session_id == session.session_id)
            .where(leases.c.harness_id == session.harness_id)
            .order_by(leases.c.created_at.desc(), leases.c.lease_id.desc())
            .limit(1)
        )
        rows = self._store.all(stmt)
        return row_to_lease(rows[0]) if rows else None

    def session_ended_lease_ids(self) -> set[str]:
        st = self._store
        newest_spawn = (
            st.select(lease_spawns, lease_spawns.c.lease_id, func.max(lease_spawns.c.spawned_at).label("spawned_at"))
            .group_by(lease_spawns.c.lease_id)
            .subquery()
        )
        stmt = (
            st.select(
                st.scope_join(
                    session_ends, newest_spawn, newest_spawn.c.lease_id == session_ends.c.lease_id, isouter=True
                ),
                session_ends.c.lease_id,
            )
            # No spawn fact: fall back to the unscoped reading, which over-reports
            # "declared done" and so can only suppress a resume, never invent one.
            .where(or_(newest_spawn.c.spawned_at.is_(None), session_ends.c.ended_at >= newest_spawn.c.spawned_at))
            .distinct()
        )
        return {str(r.lease_id) for r in self._store.all(stmt)}

    def session_preamble_fingerprint(self, session: SessionReference) -> PreambleFingerprint | None:
        # Ordered on the autoincrement pk, not on `recorded_at` or implicit insert order
        # (`bzh:sql-portable`).
        rows = self._store.all(
            self._store.select(
                session_preamble_facts,
                session_preamble_facts.c.blizzard_digest,
                session_preamble_facts.c.workspace_digest,
            )
            .where(session_preamble_facts.c.session_id == session.session_id)
            .where(session_preamble_facts.c.harness_id == session.harness_id)
            .order_by(session_preamble_facts.c.id.desc())
            .limit(1)
        )
        if not rows:
            return None
        return PreambleFingerprint(blizzard=str(rows[0].blizzard_digest), workspace=str(rows[0].workspace_digest))

    # --- writes -------------------------------------------------------------

    def record_mint_owner(self, lease_id: str, harness_id: str) -> None:
        # `session_id` is untouched — spawn-return alone sets it, together with the same
        # `harness_id` value this stamps ahead of it.
        with self._store.begin() as conn:
            conn.execute(self._store.update(leases).where(leases.c.lease_id == lease_id).values(harness_id=harness_id))
        _log.info("mint owner recorded", lease_id=lease_id, harness_id=harness_id)

    def record_session_end(self, *, lease_id: str, ended_at: datetime) -> None:
        with self._store.begin() as conn:
            conn.execute(self._store.insert(session_ends).values(lease_id=lease_id, ended_at=ended_at))
        _log.info("session end recorded", lease_id=lease_id)

    def record_session_preamble(
        self, session: SessionReference, *, fingerprint: PreambleFingerprint, at: datetime
    ) -> None:
        # A plain append, no check-then-insert: a per-spawn fact whose newest row is the
        # answer, not a once-per-key guard.
        with self._store.begin() as conn:
            conn.execute(
                self._store.insert(session_preamble_facts).values(
                    session_id=session.session_id,
                    harness_id=session.harness_id,
                    blizzard_digest=fingerprint.blizzard,
                    workspace_digest=fingerprint.workspace,
                    recorded_at=at,
                )
            )
        _log.info("session preamble recorded", session_id=session.session_id, harness_id=session.harness_id)


_lease_session_store_conforms: type[IWriteLeaseSessionRepository] = LeaseSessionStore
