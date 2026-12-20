"""SQLAlchemy adapter for the routine repository seam (package-private).

All ``sqlalchemy`` usage is confined here (``bzh:dependency-inversion``). Slug uniqueness is enforced
by :class:`~winter_fleet.hub.domain.garden.routines.RoutineAuthoring`; ``uq_routines_project_slug`` backstops
a concurrent create, its ``IntegrityError`` re-raised as ``RoutineSlugTakenError``, never swallowed.
The default and linked scopes are stored by ``scope_id`` and read back as slugs, each resolved within
the routine's project. Every write — a scope link or unlink among them — commits its change row in the same
transaction."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, Row, Select
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from winter_fleet.foundation.roles import adapter_model
from winter_fleet.foundation.store.batching import id_batches
from winter_fleet.foundation.store.units import create_in_unit
from winter_fleet.hub.domain.config.changes import ConfigChange
from winter_fleet.hub.domain.config.errors import ConfigRevisionConflict
from winter_fleet.hub.domain.garden.routines import IWriteRoutineRepository, Routine, RoutineSlugTakenError
from winter_fleet.hub.domain.kernel.transactions import Transaction
from winter_fleet.hub.domain.urgency.model import UrgencyId

# Appends the config audit record on the caller's connection, atomically with the write.
# ast-grep-ignore: bzh:hub-store-adapter-imports
from winter_fleet.hub.store.internal.config_change_store import append_change
from winter_fleet.hub.store.internal.newest_fact import newest_retired_select

# Resolves scope ids on the caller's connection.
# ast-grep-ignore: bzh:hub-store-adapter-imports
from winter_fleet.hub.store.internal.scope_store import scope_id_of, scope_ids_of
from winter_fleet.hub.store.schema import routine_lifecycle_facts, routine_scopes, routines, scopes
from winter_fleet.hub.store.scoped import ScopedConnections, ScopedStatements, statements_of
from winter_fleet.hub.store.transactions import connection_in


@adapter_model
@dataclass(frozen=True)
class ModelColumn:
    """``routines.default_model``'s column shape — a JSON ``list[str]``, the
    ``chunks.default_model`` shape. An empty preference list writes
    ``NULL`` rather than ``"[]"``, so "express no preference" reads identically
    however the routine reached it."""

    def encode(self, preferences: list[str]) -> str | None:
        return json.dumps(list(preferences)) if preferences else None

    def decode(self, value: str | None) -> list[str]:
        return [str(m) for m in json.loads(value)] if value else []


MODEL = ModelColumn()
HARNESSES = ModelColumn()


def _columns(stmts: ScopedStatements, routine: Routine) -> dict[str, object]:
    return {
        "name": routine.name,
        "graph_name": routine.graph_name,
        "default_scope_id": scope_id_of(stmts, routine.default_scope_slug, routine.project_id),
        "default_model": MODEL.encode(routine.default_model),
        "default_effort": routine.default_effort,
        "default_harnesses": HARNESSES.encode(routine.default_harnesses),
        "default_urgency_id": routine.default_urgency_id,
    }


def link_scope(conn: Connection, routine: Routine, scope_slug: str, *, at: datetime) -> None:
    """Link the scope ``scope_slug`` names in ``routine``'s project into its set inside the
    caller's transaction, stamping ``linked_at`` with ``at``; a no-op, keeping the first stamp,
    when already linked."""
    stmts = statements_of(conn)
    links = stmts.scope_join(routine_scopes, scopes, routine_scopes.c.scope_id == scopes.c.scope_id)
    linked = conn.execute(
        stmts.select(links, routine_scopes.c.scope_id).where(
            routine_scopes.c.routine_id == routine.routine_id,
            scopes.c.project_id == routine.project_id,
            scopes.c.slug == scope_slug,
        )
    ).first()
    if linked is None:
        conn.execute(
            stmts.insert(routine_scopes).values(
                routine_id=routine.routine_id,
                scope_id=scope_id_of(stmts, scope_slug, routine.project_id),
                linked_at=at,
            )
        )


def move_revision(conn: Connection, routine: Routine, from_revision: int, **values: object) -> None:
    """Compare-and-set the routine's revision from ``from_revision`` to ``routine.revision``,
    writing ``values`` beside it; :class:`ConfigRevisionConflict` when the stored revision has moved."""
    moved = conn.execute(
        statements_of(conn)
        .update(routines)
        .where(routines.c.routine_id == routine.routine_id, routines.c.revision == from_revision)
        .values(revision=routine.revision, **values)
    ).rowcount
    if moved != 1:
        current = conn.execute(
            statements_of(conn).select(routines, routines.c.revision).where(routines.c.routine_id == routine.routine_id)
        ).scalar_one()
        raise ConfigRevisionConflict("routine", routine.slug, current=current)


def insert_routine(conn: Connection, routine: Routine, change: ConfigChange) -> None:
    """The create body, inside the caller's transaction: the row, its default-scope link, and the change."""
    conn.execute(
        statements_of(conn)
        .insert(routines)
        .values(
            routine_id=routine.routine_id,
            project_id=routine.project_id,
            slug=routine.slug,
            **_columns(statements_of(conn), routine),
            created_at=routine.created_at,
            revision=routine.revision,
        )
    )
    link_scope(conn, routine, routine.default_scope_slug, at=change.recorded_at)
    append_change(conn, change)


def update_routine(conn: Connection, routine: Routine, from_revision: int, change: ConfigChange) -> None:
    """The edit body, inside the caller's transaction: the compare-and-set, the default-scope link, the change."""
    move_revision(conn, routine, from_revision, **_columns(statements_of(conn), routine))
    link_scope(conn, routine, routine.default_scope_slug, at=change.recorded_at)
    append_change(conn, change)


def record_routine_lifecycle(
    conn: Connection,
    routine: Routine,
    *,
    retired: bool,
    from_revision: int,
    at: datetime,
    by: str,
    change: ConfigChange,
) -> None:
    """The lifecycle body, inside the caller's transaction: the compare-and-set, the fact, the change."""
    move_revision(conn, routine, from_revision)
    conn.execute(
        statements_of(conn)
        .insert(routine_lifecycle_facts)
        .values(routine_id=routine.routine_id, retired=retired, set_at=at, set_by=by)
    )
    append_change(conn, change)


def set_linked_scopes(
    conn: Connection, routine: Routine, linked: Sequence[str], *, from_revision: int, change: ConfigChange
) -> None:
    """Move ``routine``'s linked set to exactly the scopes named ``linked`` with the
    compare-and-set and the change."""
    move_revision(conn, routine, from_revision)
    stmts = statements_of(conn)
    existing = set(
        conn.execute(
            stmts.select(routine_scopes, routine_scopes.c.scope_id).where(
                routine_scopes.c.routine_id == routine.routine_id
            )
        ).scalars()
    )
    resolved = scope_ids_of(conn, linked, routine.project_id)
    desired = set(resolved.values())
    for batch in id_batches(sorted(existing - desired)):
        conn.execute(
            stmts.delete(routine_scopes).where(
                routine_scopes.c.routine_id == routine.routine_id, routine_scopes.c.scope_id.in_(batch)
            )
        )
    additions = desired - existing
    rows: list[dict[str, object]] = [
        {"routine_id": routine.routine_id, "scope_id": scope_id, "linked_at": change.recorded_at}
        for scope_id in sorted(additions)
    ]
    rows.extend(
        {"routine_id": routine.routine_id, "scope_id": None, "linked_at": change.recorded_at}
        for _ in set(linked) - resolved.keys()
    )
    for batch in id_batches(rows):
        conn.execute(stmts.insert(routine_scopes), list(batch))
    append_change(conn, change)


def clear_default_urgency(
    conn: Connection, routine: Routine, *, from_revision: int, urgency_id: str, change: ConfigChange
) -> bool:
    """Clear the routine's default urgency and move its revision to ``routine.revision``, with ``change``, only while
    it stands at ``from_revision`` still naming ``urgency_id``; whether it wrote."""
    moved = conn.execute(
        statements_of(conn)
        .update(routines)
        .where(
            routines.c.routine_id == routine.routine_id,
            routines.c.revision == from_revision,
            routines.c.default_urgency_id == urgency_id,
        )
        .values(revision=routine.revision, default_urgency_id=None)
    ).rowcount
    if moved != 1:
        return False
    append_change(conn, change)
    return True


def _routine_select(stmts: ScopedStatements) -> Select[Any]:
    """Every ``routines`` column beside its default scope's slug, labelled
    ``default_scope_slug`` — the one read :meth:`RoutineStore._of` maps."""
    with_scope = stmts.scope_join(routines, scopes, routines.c.default_scope_id == scopes.c.scope_id)
    return stmts.select(with_scope, *routines.c, scopes.c.slug.label("default_scope_slug"))


class RoutineStore:
    """Read-write routine adapter over the hub store engine."""

    def __init__(self, store: ScopedConnections) -> None:
        self._store = store

    def create(
        self,
        routine: Routine,
        *,
        change: ConfigChange,
        transaction: Transaction | None = None,
    ) -> Routine:
        def insert(conn: Connection) -> None:
            insert_routine(conn, routine, change)

        if transaction is not None:
            with connection_in(self._store, transaction, "create", write=True) as conn:
                holder = statements_of(conn).select(routines, routines.c.routine_id)
                create_in_unit(
                    conn,
                    insert,
                    holder=holder.where(routines.c.project_id == routine.project_id, routines.c.slug == routine.slug),
                    taken=RoutineSlugTakenError(routine.slug),
                )
            return routine
        try:
            with self._store.write("create", expect=(IntegrityError,)) as conn:
                insert(conn)
        except IntegrityError as exc:
            # The post-write re-check: a concurrent create that took the slug first
            # loses here, and reads as the same refusal the domain's pre-check raises.
            if self.get_by_slug(routine.project_id, routine.slug) is not None:
                raise RoutineSlugTakenError(routine.slug) from exc
            raise
        return routine

    def update(
        self,
        routine: Routine,
        *,
        from_revision: int,
        change: ConfigChange,
        transaction: Transaction | None = None,
    ) -> Routine:
        with (
            connection_in(self._store, transaction, "update", write=True)
            if transaction is not None
            else self._store.write("update", expect=(ConfigRevisionConflict,))
        ) as conn:
            update_routine(conn, routine, from_revision, change)
        return routine

    def link(self, routine: Routine, scope_slug: str, *, from_revision: int, change: ConfigChange) -> Routine:
        with self._store.write("link", expect=(ConfigRevisionConflict,)) as conn:
            move_revision(conn, routine, from_revision)
            link_scope(conn, routine, scope_slug, at=change.recorded_at)
            append_change(conn, change)
        return routine

    def unlink(self, routine: Routine, scope_slug: str, *, from_revision: int, change: ConfigChange) -> Routine:
        with self._store.write("unlink", expect=(ConfigRevisionConflict,)) as conn:
            move_revision(conn, routine, from_revision)
            conn.execute(
                self._store.delete(routine_scopes).where(
                    routine_scopes.c.routine_id == routine.routine_id,
                    routine_scopes.c.scope_id == scope_id_of(self._store, scope_slug, routine.project_id),
                )
            )
            append_change(conn, change)
        return routine

    def naming_urgency(self, urgency_id: UrgencyId, *, transaction: Transaction) -> list[Routine]:
        with connection_in(self._store, transaction, "naming_urgency") as conn:
            rows = conn.execute(
                _routine_select(self._store)
                .where(routines.c.default_urgency_id == urgency_id)
                .order_by(routines.c.routine_id)
            ).all()
            retired = _retired_ids(conn, [row.routine_id for row in rows])
        return [self._of(row, retired=row.routine_id in retired) for row in rows]

    def clear_default_urgency(
        self,
        routine: Routine,
        *,
        from_revision: int,
        urgency_id: UrgencyId,
        change: ConfigChange,
        transaction: Transaction,
    ) -> bool:
        with connection_in(self._store, transaction, "clear_default_urgency", write=True) as conn:
            return clear_default_urgency(
                conn, routine, from_revision=from_revision, urgency_id=urgency_id, change=change
            )

    def record_lifecycle(
        self, routine: Routine, *, retired: bool, from_revision: int, at: datetime, by: str, change: ConfigChange
    ) -> Routine:
        """Append a ``routine.retired``/``routine.enabled`` fact — newest-fact-wins — with
        the revision move and the change row."""
        with self._store.write("record_lifecycle", expect=(ConfigRevisionConflict,)) as conn:
            record_routine_lifecycle(
                conn, routine, retired=retired, from_revision=from_revision, at=at, by=by, change=change
            )
        return routine

    def get(self, routine_id: str) -> Routine | None:
        return self._one(routines.c.routine_id == routine_id, "get")

    def get_by_slug(self, project_id: str, slug: str) -> Routine | None:
        return self._one((routines.c.project_id == project_id) & (routines.c.slug == slug), "get_by_slug")

    def get_many_by_slug(self, project_id: str, slugs: Sequence[str]) -> dict[str, Routine]:
        found: dict[str, Routine] = {}
        if not slugs:
            return found
        with self._store.read("get_many_by_slug") as conn:
            for batch in id_batches(slugs):
                rows = conn.execute(
                    _routine_select(self._store).where(routines.c.project_id == project_id, routines.c.slug.in_(batch))
                ).all()
                retired = _retired_ids(conn, [row.routine_id for row in rows])
                found.update({row.slug: self._of(row, retired=row.routine_id in retired) for row in rows})
        return found

    def _one(self, where: ColumnElement[bool], operation: str) -> Routine | None:
        with self._store.read(operation) as conn:
            row = conn.execute(_routine_select(self._store).where(where)).one_or_none()
            if row is None:
                return None
            return self._of(row, retired=_is_retired(conn, row.routine_id))

    def list_all(self, project_id: str | None = None) -> list[Routine]:
        stmt = _routine_select(self._store)
        if project_id is not None:
            stmt = stmt.where(routines.c.project_id == project_id)
        with self._store.read("list_all") as conn:
            rows = conn.execute(stmt.order_by(routines.c.created_at.desc())).all()
            retired = _retired_ids(conn)
        return [self._of(row, retired=row.routine_id in retired) for row in rows]

    def is_retired(self, routine_id: str) -> bool:
        with self._store.read("is_retired") as conn:
            return _is_retired(conn, routine_id)

    def retired_ids(self) -> set[str]:
        """Every routine id whose newest lifecycle fact reads retired — mirrors
        ``ScopeStore.retired_slugs``."""
        with self._store.read("retired_ids") as conn:
            return _retired_ids(conn)

    @staticmethod
    def _of(row: Row[Any], *, retired: bool) -> Routine:
        return Routine(
            routine_id=row.routine_id,
            slug=row.slug,
            name=row.name,
            graph_name=row.graph_name,
            default_scope_slug=row.default_scope_slug,
            created_at=row.created_at,
            project_id=row.project_id,
            default_model=MODEL.decode(row.default_model),
            default_effort=row.default_effort,
            default_harnesses=HARNESSES.decode(row.default_harnesses),
            default_urgency_id=row.default_urgency_id,
            revision=row.revision,
            retired=retired,
        )


def _is_retired(conn: Connection, routine_id: str) -> bool:
    """Newest ``routine_lifecycle_facts`` row for ``routine_id`` wins; no row reads
    not-retired (a freshly minted routine starts enabled)."""
    row = conn.execute(
        statements_of(conn)
        .select(routine_lifecycle_facts, routine_lifecycle_facts.c.retired)
        .where(routine_lifecycle_facts.c.routine_id == routine_id)
        .order_by(routine_lifecycle_facts.c.id.desc())
        .limit(1)
    ).first()
    return bool(row.retired) if row is not None else False


def _retired_ids(conn: Connection, routine_ids: Sequence[str] | None = None) -> set[str]:
    found: set[str] = set()
    for batch in id_batches(routine_ids) if routine_ids is not None else [None]:
        found.update(
            conn.execute(
                newest_retired_select(
                    statements_of(conn), routine_lifecycle_facts, routine_lifecycle_facts.c.routine_id, batch
                )
            ).scalars()
        )
    return found


_routine_store_conforms: type[IWriteRoutineRepository] = RoutineStore
