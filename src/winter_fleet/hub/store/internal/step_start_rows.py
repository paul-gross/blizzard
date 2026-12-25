"""The ``step_starts`` row helpers every store write that starts or ends a visit calls on its own connection.

A visit's row is live while ``ended_at`` is null; the partial unique index keeps at most one per chunk. Starting
writes a row only when the chunk has no live one, so a retry, a resumed session, or a later poll writes none. Ending
stamps every live row of the chunk; a write that ends a visit calls :func:`end_visit` itself, in its own transaction,
and ``tests/support/step_start_census.py`` fails one that does not."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Connection

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.ids import Id, IdPrefix
from winter_fleet.hub.domain.chunk.model import MovementKind
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.scoped import statements_of


def live_start(conn: Connection, chunk_id: str) -> str | None:
    """The chunk's live row's ``start_id``, or ``None``."""
    return conn.execute(
        statements_of(conn)
        .select(s.step_starts, s.step_starts.c.start_id)
        .where((s.step_starts.c.chunk_id == chunk_id) & s.step_starts.c.ended_at.is_(None))
    ).scalar_one_or_none()


def start_visit(conn: Connection, chunk_id: str, *, node_id: str, entered_by: str, at: datetime, clock: IClock) -> bool:
    """Write the visit's row unless the chunk already has a live one; whether it wrote. ``conn`` holds the chunk's
    row lock, so no other start races this one."""
    if live_start(conn, chunk_id) is not None:
        return False
    conn.execute(
        statements_of(conn)
        .insert(s.step_starts)
        .values(
            start_id=Id.mint(IdPrefix.STEP_START, clock).value,
            chunk_id=chunk_id,
            node_id=node_id,
            entered_by=entered_by,
            user_id=None,
            started_at=at,
            ended_at=None,
        )
    )
    return True


def end_visit(conn: Connection, chunk_id: str, *, at: datetime) -> None:
    """End the chunk's live row, if it has one."""
    conn.execute(
        statements_of(conn)
        .update(s.step_starts)
        .where((s.step_starts.c.chunk_id == chunk_id) & s.step_starts.c.ended_at.is_(None))
        .values(ended_at=at)
    )


def entered_by_movement(conn: Connection, chunk_id: str) -> str | None:
    """``<kind>:<id>`` of the chunk's newest movement — transition, migration, or restart, ranked as
    ``ChunkFacts.latest_movement`` ranks them — or ``None`` while it has not moved."""
    q = statements_of(conn)
    candidates: list[tuple[datetime, int, int, str]] = []
    row = conn.execute(
        q.select(s.transitions, s.transitions.c.transition_id, s.transitions.c.recorded_at, s.transitions.c.epoch)
        .where(s.transitions.c.chunk_id == chunk_id)
        .order_by(s.transitions.c.recorded_at.desc(), s.transitions.c.epoch.desc())
        .limit(1)
    ).first()
    if row is not None:
        candidates.append(
            (*MovementKind.TRANSITION.order_key(row.recorded_at, row.epoch), f"transition:{row.transition_id}")
        )
    row = conn.execute(
        q.select(
            s.chunk_migrations,
            s.chunk_migrations.c.migration_id,
            s.chunk_migrations.c.recorded_at,
            s.chunk_migrations.c.epoch,
        )
        .where(s.chunk_migrations.c.chunk_id == chunk_id)
        .order_by(s.chunk_migrations.c.recorded_at.desc(), s.chunk_migrations.c.epoch.desc())
        .limit(1)
    ).first()
    if row is not None:
        candidates.append(
            (*MovementKind.MIGRATION.order_key(row.recorded_at, row.epoch), f"migration:{row.migration_id}")
        )
    row = conn.execute(
        q.select(s.chunk_restarts, s.chunk_restarts.c.id, s.chunk_restarts.c.recorded_at, s.chunk_restarts.c.epoch)
        .where(s.chunk_restarts.c.chunk_id == chunk_id)
        .order_by(s.chunk_restarts.c.recorded_at.desc(), s.chunk_restarts.c.epoch.desc())
        .limit(1)
    ).first()
    if row is not None:
        candidates.append((*MovementKind.RESTART.order_key(row.recorded_at, row.epoch), f"restart:{row.id}"))
    return max(candidates)[3] if candidates else None
