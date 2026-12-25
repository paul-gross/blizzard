"""Reads of the ``step_starts`` table for the step-start component tests: a chunk's rows, oldest first, and the id of
the movement a row names."""

from __future__ import annotations

from dataclasses import dataclass

import sqlalchemy as sa

from tests.support.scaffolding import HubHarness, hub_scoped
from winter_fleet.hub.store import schema as s


@dataclass(frozen=True)
class StartRow:
    """One ``step_starts`` row as a test compares it: the node, what began the visit, the person judged, and whether
    it is live."""

    node_id: str
    entered_by: str
    user_id: str | None
    live: bool


def starts(hub: HubHarness, chunk_id: str) -> list[StartRow]:
    """``chunk_id``'s ``step_starts`` rows, oldest first: among rows started at one instant, the ended before the live
    one, in the order they ended."""
    t = s.step_starts
    with hub.engine.connect() as conn:
        rows = conn.execute(
            hub_scoped(
                sa.select(t.c.node_id, t.c.entered_by, t.c.user_id, t.c.ended_at)
                .where(t.c.chunk_id == chunk_id)
                .order_by(t.c.started_at, t.c.ended_at.is_(None), t.c.ended_at, t.c.start_id)
            )
        ).all()
    return [StartRow(r.node_id, r.entered_by, r.user_id, live=r.ended_at is None) for r in rows]


def newest_id(hub: HubHarness, table: sa.Table, chunk_id: str) -> str:
    """The id of ``chunk_id``'s newest row in ``table`` — a ``transitions``, ``chunk_migrations``, or
    ``chunk_restarts`` fact."""
    key = {"transitions": "transition_id", "chunk_migrations": "migration_id", "chunk_restarts": "id"}[table.name]
    with hub.engine.connect() as conn:
        value = conn.execute(
            hub_scoped(
                sa.select(table.c[key])
                .where(table.c.chunk_id == chunk_id)
                .order_by(table.c.recorded_at.desc(), table.c.epoch.desc())
                .limit(1)
            )
        ).scalar_one()
    return str(value)
