"""SQLAlchemy adapter for a subscription's usage-limit marks and floor clears (package-private).

Host-scoped: a subscription is this host's, shared by every runner spending it, so no statement here carries a runner
equality. Its runner-scoped twin, for a runner spending no subscription, is ``usage_limit_store``."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, Row, Table, and_, func, select

from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.store.batching import id_batches
from winter_fleet.runner.store.internal.usage_limit_rows import (
    USAGE_LIMIT_RETENTION_WINDOW,
    clear_of,
    invocation_of,
    mark_of,
    mark_values,
)
from winter_fleet.runner.store.schema import subscription_floor_clears, subscription_usage_limits
from winter_fleet.runner.store.scoped import RunnerStoreConnections
from winter_fleet.runner.throttle.usage_limits import FloorClear, IWriteSubscriptionUsageLimitRepository, UsageLimitMark

#: The area whose tables this module writes, matched against each table's ``info["owner"]``.
AREA = "host_usage_limits"

_log = get_logger("winter_fleet.runner.store")


class SubscriptionUsageLimitStore:
    """Read-write adapter over the host's subscription marks and clears."""

    def __init__(self, store: RunnerStoreConnections) -> None:
        self._store = store

    def latest_usage_limit_mark(self, slug: str) -> UsageLimitMark | None:
        marks = subscription_usage_limits
        rows = self._store.all(
            select(marks).where(marks.c.slug == slug).order_by(marks.c.marked_at.desc(), marks.c.id.desc()).limit(1)
        )
        return mark_of(rows[0]) if rows else None

    def latest_floor_clear(self, slug: str) -> FloorClear | None:
        clears = subscription_floor_clears
        rows = self._store.all(
            select(clears)
            .where(clears.c.slug == slug)
            .order_by(clears.c.cleared_at.desc(), clears.c.id.desc())
            .limit(1)
        )
        return clear_of(rows[0]) if rows else None

    def latest_usage_limit_marks_by_slug(self, slugs: Sequence[str]) -> dict[str, UsageLimitMark]:
        newest = self._newest_by_slug(subscription_usage_limits, "marked_at", slugs)
        return {slug: mark_of(row) for slug, row in newest.items()}

    def latest_floor_clears_by_slug(self, slugs: Sequence[str]) -> dict[str, FloorClear]:
        newest = self._newest_by_slug(subscription_floor_clears, "cleared_at", slugs)
        return {slug: clear_of(row) for slug, row in newest.items()}

    def _newest_by_slug(self, table: Table, at: str, slugs: Sequence[str]) -> dict[str, Row[Any]]:
        """Each slug's newest ``table`` row by ``at`` — the singulars' ``(at, id)`` order, kept portable by joining each
        slug's ``max(at)`` back and breaking a same-instant tie on ``id`` in the statement's own order."""
        newest: dict[str, Row[Any]] = {}
        if not slugs:
            return newest
        with self._store.connect() as conn:
            for batch in id_batches(slugs):
                latest = (
                    select(table.c.slug, func.max(table.c[at]).label("at"))
                    .where(table.c.slug.in_(batch))
                    .group_by(table.c.slug)
                    .subquery()
                )
                stmt = (
                    select(table)
                    .join(latest, and_(table.c.slug == latest.c.slug, table.c[at] == latest.c.at))
                    .order_by(table.c.id.desc())
                )
                for row in conn.execute(stmt):
                    # Highest id first, so a slug's first row is its same-instant tie's winner.
                    newest.setdefault(str(row.slug), row)
        return newest

    def record_usage_limit_mark(self, slug: str, mark: UsageLimitMark) -> bool:
        marks = subscription_usage_limits
        # Check-then-insert (`bzh:sql-portable`); the unique invocation backs it.
        with self._store.begin() as conn:
            if conn.execute(select(marks.c.id).where(invocation_of(marks, mark))).first() is not None:
                return False
            conn.execute(marks.insert().values(slug=slug, **mark_values(mark)))
        _log.info("usage limit marked", slug=slug, lease_id=mark.lease_id, resets_at=mark.resets_at)
        return True

    def record_floor_clear(self, slug: str, clear: FloorClear) -> None:
        with self._store.begin() as conn:
            conn.execute(subscription_floor_clears.insert().values(slug=slug, cleared_at=clear.cleared_at, by=clear.by))
        _log.info("floor cleared", slug=slug, by=clear.by)

    def prune_usage_limits(self, *, now: datetime) -> int:
        cutoff = now - USAGE_LIMIT_RETENTION_WINDOW
        with self._store.begin() as conn:
            return _prune(conn, subscription_usage_limits, "marked_at", cutoff) + _prune(
                conn, subscription_floor_clears, "cleared_at", cutoff
            )


def _prune(conn: Connection, table: Table, at: str, cutoff: datetime) -> int:
    newest = table.alias(f"newest_{table.name}")
    latest = select(func.max(newest.c[at])).where(newest.c.slug == table.c.slug).scalar_subquery()
    # `< latest` (never `<=`) keeps every row tied for a slug's newest.
    return conn.execute(table.delete().where(and_(table.c[at] < cutoff, table.c[at] < latest))).rowcount


_subscription_usage_limit_store_conforms: type[IWriteSubscriptionUsageLimitRepository] = SubscriptionUsageLimitStore
