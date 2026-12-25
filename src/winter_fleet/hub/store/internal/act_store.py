"""SQLAlchemy adapter for the act seam (package-private).

Append-only: each act is one ``acts`` row, written on the connection of the change it names and never updated. Its
instant arrives already stamped (``bzh:injected-clock``)."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

import sqlalchemy as sa
from sqlalchemy import Row

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.crash import crashpoint
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.hub.domain.accountability.model import Act, Subject, ViaKind
from winter_fleet.hub.domain.accountability.ports import ActPage, IWriteActRepository
from winter_fleet.hub.domain.kernel.pagination import MalformedCursor
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction
from winter_fleet.hub.domain.projects.model import ProjectId
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.scoped import ScopedConnections
from winter_fleet.hub.store.transactions import connection_for

_CP_AFTER_CHANGE_BEFORE_ACT = crashpoint(
    "act.after-change.before-record", "a change is written, its act is not, and neither is committed"
)

_t = s.acts


class ActStore:
    """Read-write adapter over ``acts``."""

    def __init__(self, store: ScopedConnections) -> None:
        self._store = store

    def chunk_acts(self, chunk_id: str, *, cursor: str | None, limit: int) -> ActPage:
        if limit < 1:
            raise ValueError(f"limit must be at least 1, got {limit}")
        with self._store.read("chunk_acts") as conn:
            page = self._store.select(_t).where(_t.c.chunk_id == chunk_id)
            if cursor is not None:
                after = conn.execute(
                    self._store.select(_t, _t.c.at).where(_t.c.act_id == cursor, _t.c.chunk_id == chunk_id)
                ).scalar_one_or_none()
                if after is None:
                    raise MalformedCursor(cursor)
                page = page.where(sa.or_(_t.c.at < after, sa.and_(_t.c.at == after, _t.c.act_id < cursor)))
            rows = conn.execute(page.order_by(_t.c.at.desc(), _t.c.act_id.desc()).limit(limit + 1)).all()
        acts = [_act(row) for row in rows[:limit]]
        return ActPage(acts=acts, next_cursor=acts[-1].act_id if len(rows) > limit else None)

    def record(self, act: Act, *, transaction: LockedTransaction) -> None:
        conn = connection_for(self._store, transaction)
        _CP_AFTER_CHANGE_BEFORE_ACT.reached()
        identity_id, identity_name = act.identity if act.identity is not None else (None, None)
        conn.execute(
            self._store.insert(_t).values(
                act_id=act.act_id,
                at=act.at,
                kind=act.kind,
                verb=None if act.verb is None else str(act.verb),
                project_id=act.project_id,
                subject_kind=act.subject.kind,
                subject_id=act.subject.id,
                subject_name=act.subject.name,
                chunk_id=act.chunk_id,
                user_id=act.user_id,
                identity_id=identity_id,
                identity_name=identity_name,
                via=str(act.via),
                via_id=act.via_id,
                via_name=act.via_name,
            )
        )


def _known[E: StrEnum](vocabulary: type[E], name: str) -> E | Unrecognized:
    try:
        return vocabulary(name)
    except ValueError:
        return Unrecognized(name)


def _act(row: Row[Any]) -> Act:
    return Act(
        act_id=row.act_id,
        at=row.at,
        kind=row.kind,
        verb=None if row.verb is None else _known(Permission, row.verb),
        project_id=None if row.project_id is None else ProjectId(row.project_id),
        subject=Subject(kind=row.subject_kind, id=row.subject_id, name=row.subject_name),
        chunk_id=row.chunk_id,
        user_id=row.user_id,
        identity=None if row.identity_id is None else (row.identity_id, row.identity_name),
        via=_known(ViaKind, row.via),
        via_id=row.via_id,
        via_name=row.via_name,
    )


_acts_conform: type[IWriteActRepository] = ActStore
