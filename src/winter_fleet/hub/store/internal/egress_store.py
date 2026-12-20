"""SQLAlchemy adapter for the egress export seam (package-private).

Reads the cursor and its latch and appends the cursor's fact rows (``bzh:facts-not-status``). Usage facts past a cursor
position span every tenant, so they come from the sweep corpus (:class:`IReadUsageCorpus`)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, Row, insert

from winter_fleet.hub.domain.kernel.locks import HubLock
from winter_fleet.hub.domain.observability.egress.config import EGRESS_DATASETS
from winter_fleet.hub.domain.observability.egress.repository import (
    EgressCheckpoint,
    EgressWriteFailure,
    EventsPosition,
    IReadUsageCorpus,
    IWriteEgressCursor,
    UsagePosition,
)
from winter_fleet.hub.domain.observability.egress.rows import AttributedUsage
from winter_fleet.hub.domain.observability.hub_events import HubEventKind, IReadHubEventLog
from winter_fleet.hub.domain.observability.tracing.cursor import CursorKey
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.errors import HubStoreConnections
from winter_fleet.hub.store.internal.open_tenants import OPEN_TENANTS
from winter_fleet.hub.store.locking import lock_hub
from winter_fleet.hub.tenancy import TenantId

_FAILED: HubEventKind = "egress-write-failed"
_LATCH_KINDS: tuple[HubEventKind, ...] = (_FAILED, "egress-write-recovered")
_NO_FILES = json.dumps([])


class EgressStore:
    """The egress export's usage reads and its cursor's appends. The cursor is hub-level, and so are the export's
    failure and recovery events, read from ``hub_events``."""

    def __init__(self, store: HubStoreConnections, *, hub_events: IReadHubEventLog, usage: IReadUsageCorpus) -> None:
        self._store = store
        self._hub_events = hub_events
        self._usage = usage

    def newest_cursor(self, dataset: str) -> EgressCheckpoint | None:
        with self._store.read("egress_newest_cursor") as conn:
            row = _current(conn, dataset)
        return _cursor(row) if row is not None else None

    def newest_recorded_cursor(self, dataset: str) -> EgressCheckpoint | None:
        c = s.egress_cursor.c
        stmt = (
            OPEN_TENANTS.select(s.egress_cursor)
            .where(c.dataset == dataset)
            .order_by(c.recorded_at.desc(), c.id.desc())
            .limit(1)
        )
        with self._store.read("egress_newest_cursor") as conn:
            row = conn.execute(stmt).first()
        return _cursor(row) if row is not None else None

    def newest_cursor_with_files(self) -> EgressCheckpoint | None:
        """The newest row that placed files across the datasets — one indexed read per dataset."""
        c = s.egress_cursor.c
        newest: list[EgressCheckpoint] = []
        for dataset in EGRESS_DATASETS:
            stmt = (
                OPEN_TENANTS.select(s.egress_cursor)
                .where(c.dataset == dataset, c.files != _NO_FILES)
                .order_by(c.recorded_at.desc(), c.id.desc())
                .limit(1)
            )
            with self._store.read("egress_newest_cursor_with_files") as conn:
                row = conn.execute(stmt).first()
            if row is not None:
                newest.append(_cursor(row))
        return max(newest, key=lambda record: record.recorded_at, default=None)

    def newest_egress_failure(self) -> EgressWriteFailure | None:
        """The newest failure event — filtered in the query, so a later recovery never hides it."""
        event = self._hub_events.newest((_FAILED,))
        return EgressWriteFailure(event.at, event.message) if event is not None else None

    def usage_after(self, position: UsagePosition, until: datetime, limit: int) -> Sequence[AttributedUsage]:
        return self._usage.usage_after(position, until, limit)

    def newest_egress_latch(self) -> HubEventKind | None:
        """The newer of the two latch kinds' newest events."""
        event = self._hub_events.newest(_LATCH_KINDS)
        return next((k for k in _LATCH_KINDS if event is not None and k == event.kind), None)

    def append_cursor(self, record: EgressCheckpoint, *, after: int | None) -> bool:
        with self._store.write("egress_append_cursor") as conn:
            lock_hub(conn, HubLock.EGRESS_CURSOR)
            previous = _current(conn, record.dataset)
            if (previous.id if previous is not None else None) != after:
                return False
            _insert(conn, record, previous.append_order + 1 if previous is not None else 1)
        return True

    def reset_cursor(self, record: EgressCheckpoint) -> EgressCheckpoint | None:
        with self._store.write("egress_reset_cursor") as conn:
            lock_hub(conn, HubLock.EGRESS_CURSOR)
            previous = _current(conn, record.dataset)
            _insert(conn, record, previous.append_order + 1 if previous is not None else 1)
        return _cursor(previous) if previous is not None else None


def _current(conn: Connection, dataset: str) -> Row[Any] | None:
    c = s.egress_cursor.c
    return conn.execute(
        OPEN_TENANTS.select(s.egress_cursor)
        .where(c.dataset == dataset)
        .order_by(c.append_order.desc(), c.recorded_at.desc(), c.id.desc())
        .limit(1)
    ).first()


def _insert(conn: Connection, record: EgressCheckpoint, order: int) -> None:
    step, events = record.step, record.events
    conn.execute(
        insert(s.egress_cursor).values(
            dataset=record.dataset,
            append_order=order,
            position_at=step.at if step is not None else events.at if events is not None else None,
            chunk_id=step.chunk_id if step is not None else None,
            epoch=step.epoch if step is not None else None,
            decision_id=step.decision_id if step is not None else None,
            segment_id=events.segment_id if events is not None else None,
            extractor_version=events.extractor_version if events is not None else None,
            events_tenant_id=events.tenant if events is not None else None,
            usage_recorded_at=record.usage.recorded_at,
            usage_id=record.usage.usage_id,
            row_count=record.row_count,
            files=json.dumps(list(record.files)),
            recorded_at=record.recorded_at,
        )
    )


def _cursor(row: Row[Any]) -> EgressCheckpoint:
    events = (
        EventsPosition(row.position_at, row.segment_id, row.extractor_version or "", _tenant(row.events_tenant_id))
        if row.segment_id is not None
        else None
    )
    step = (
        CursorKey(row.position_at, row.chunk_id or "", row.epoch or 0, row.decision_id or "")
        if row.position_at is not None and events is None
        else None
    )
    return EgressCheckpoint(
        dataset=row.dataset,
        step=step,
        usage=UsagePosition(row.usage_recorded_at, row.usage_id),
        row_count=row.row_count,
        files=tuple(json.loads(row.files)),
        recorded_at=row.recorded_at,
        events=events,
        cursor_id=row.id,
    )


_egress_store_conforms: type[IWriteEgressCursor] = EgressStore


def _tenant(value: str | None) -> TenantId | None:
    """The events position's tenant; a position recorded without one stands past every tenant at its time,
    segment and version."""
    return TenantId(value) if value is not None else None
