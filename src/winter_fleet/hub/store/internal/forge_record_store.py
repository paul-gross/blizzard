"""SQLAlchemy adapter for the forge record seams (package-private).

All ``sqlalchemy`` usage is confined here (``bzh:dependency-inversion``). Retired derives from the append-only
``forge_lifecycle_facts`` table, newest-fact-wins per id (``bzh:facts-not-status``). Every write commits its change row
in the same transaction, and every address it stores is canonical.

An edit, a retire and an enable run in the caller's unit, which declares the forge's keyed lock; every repository or
work-source write naming the forge declares it too, so a retire and an enable racing on one forge wait for each other's
commit. Whether a forge may be retired is the domain's judgment, not this adapter's."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy.engine import Connection, Row
from sqlalchemy.exc import IntegrityError

from winter_fleet.foundation.roles import adapter_model
from winter_fleet.foundation.store.batching import id_batches
from winter_fleet.hub.domain.config.changes import ConfigChange
from winter_fleet.hub.domain.config.errors import ConfigRevisionConflict
from winter_fleet.hub.domain.config.forges import (
    ConfiguredForge,
    ForgeFields,
    ForgeId,
    ForgeOriginTaken,
    ForgeSlug,
    ForgeSlugTaken,
    IWriteForgeRepository,
    canonical_origin,
    forge_lock,
    resolve_forge_reference,
)
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction, ReadTransaction

# Appends the config audit record on the caller's connection, atomically with the write.
# ast-grep-ignore: bzh:hub-store-adapter-imports
from winter_fleet.hub.store.internal.config_change_store import append_change
from winter_fleet.hub.store.internal.former_slugs import SlugTables
from winter_fleet.hub.store.internal.newest_fact import newest_retired_select
from winter_fleet.hub.store.schema import (
    forge_former_slugs,
    forge_lifecycle_facts,
    forges,
)
from winter_fleet.hub.store.scoped import ScopedConnections, statements_of
from winter_fleet.hub.store.transactions import connection_for, connection_in

_SLUGS = SlugTables(forges, forge_former_slugs, "forge_id", ForgeSlugTaken)


@adapter_model
@dataclass(frozen=True)
class StandingForge:
    """What a repository write reads of the forge it names to label a taken coordinate: its addresses, kind, slug,
    and whether it is retired."""

    forge_id: str
    slug: str
    kind: str
    api_base: str
    web_base: str | None
    retired: bool

    @property
    def label(self) -> str:
        return f"{self.slug} ({self.api_base})"


def standing_forge(conn: Connection, forge_id: str) -> StandingForge | None:
    """The forge ``forge_id`` names, inside the caller's transaction — ``None`` when there is none."""
    row = conn.execute(statements_of(conn).select(forges).where(forges.c.forge_id == forge_id)).first()
    if row is None:
        return None
    retired = forge_id in _retired_ids(conn, [ForgeId(forge_id)])
    return StandingForge(row.forge_id, row.slug, row.kind, row.api_base, row.web_base, retired)


def _retired_ids(conn: Connection, ids: list[ForgeId] | None = None) -> set[str]:
    facts = forge_lifecycle_facts
    found: set[str] = set()
    for batch in id_batches(ids) if ids is not None else [None]:
        found.update(conn.execute(newest_retired_select(statements_of(conn), facts, facts.c.forge_id, batch)).scalars())
    return found


def _origin_holder(conn: Connection, record: ConfiguredForge) -> str | None:
    row = conn.execute(
        statements_of(conn)
        .select(forges, forges.c.slug)
        .where(forges.c.api_base == record.fields.api_base, forges.c.forge_id != record.forge_id)
    ).first()
    return None if row is None else row.slug


def _columns(record: ConfiguredForge) -> dict[str, object]:
    f = record.fields
    return {
        "slug": record.slug,
        "name": record.name,
        "api_base": canonical_origin(f.api_base),
        "web_base": None if f.web_base is None else canonical_origin(f.web_base),
        "rate_reserve_watching_pct": f.rate_reserve_watching_pct,
        "rate_reserve_sweeping_pct": f.rate_reserve_sweeping_pct,
        "attempt_timeout_seconds": f.attempt_timeout_seconds,
        "retry_delays_seconds": None if f.retry_delays_seconds is None else json.dumps(list(f.retry_delays_seconds)),
    }


def insert_forge(conn: Connection, record: ConfiguredForge, change: ConfigChange) -> None:
    """The create body, inside the caller's transaction. :class:`ForgeSlugTaken` or :class:`ForgeOriginTaken` when
    refused."""
    _SLUGS.claim(conn, record.forge_id, record.slug)
    holder = _origin_holder(conn, record)
    if holder is not None:
        raise ForgeOriginTaken(record.fields.api_base, holder=holder)
    conn.execute(
        statements_of(conn)
        .insert(forges)
        .values(
            forge_id=record.forge_id,
            kind=record.kind,
            **_columns(record),
            revision=record.revision,
            created_at=record.created_at,
            created_by=record.created_by,
        )
    )
    append_change(conn, change)


def update_forge(
    conn: Connection, record: ConfiguredForge, from_revision: int, left_slug: str | None, change: ConfigChange
) -> None:
    """The compare-and-set edit body, inside the caller's transaction, moving the slug when ``left_slug`` is set."""
    if left_slug is not None:
        _SLUGS.claim(conn, record.forge_id, record.slug)
    holder = _origin_holder(conn, record)
    if holder is not None:
        raise ForgeOriginTaken(record.fields.api_base, holder=holder)
    moved = conn.execute(
        statements_of(conn)
        .update(forges)
        .where(forges.c.forge_id == record.forge_id, forges.c.revision == from_revision)
        .values(**_columns(record), revision=record.revision)
    ).rowcount
    if moved != 1:
        raise ConfigRevisionConflict("forge", record.forge_id, current=_revision(conn, record.forge_id))
    if left_slug is not None:
        _SLUGS.release(conn, record.forge_id, left_slug, left_at=change.recorded_at)
    append_change(conn, change)


def record_forge_lifecycle(
    conn: Connection,
    record: ConfiguredForge,
    *,
    retired: bool,
    from_revision: int,
    at: datetime,
    by: str,
    change: ConfigChange,
) -> None:
    """The retire/enable body, inside the caller's transaction."""
    moved = conn.execute(
        statements_of(conn)
        .update(forges)
        .where(forges.c.forge_id == record.forge_id, forges.c.revision == from_revision)
        .values(revision=record.revision)
    ).rowcount
    if moved != 1:
        raise ConfigRevisionConflict("forge", record.forge_id, current=_revision(conn, record.forge_id))
    conn.execute(
        statements_of(conn)
        .insert(forge_lifecycle_facts)
        .values(forge_id=record.forge_id, retired=retired, set_at=at, set_by=by)
    )
    append_change(conn, change)


def _revision(conn: Connection, forge_id: str) -> int:
    return conn.execute(
        statements_of(conn).select(forges, forges.c.revision).where(forges.c.forge_id == forge_id)
    ).scalar_one()


def _lost_race(conn: Connection, record: ConfiguredForge) -> ForgeOriginTaken | ForgeSlugTaken:
    """The refusal a write that lost the origin or the slug to a concurrent one reads as, on ``conn``."""
    holder = _origin_holder(conn, record)
    return ForgeOriginTaken(record.fields.api_base, holder=holder) if holder else ForgeSlugTaken(record.slug)


def forge_holding(conn: Connection, api_base: str) -> ConfiguredForge | None:
    """The forge, retired or not, whose API origin is ``api_base``, inside the caller's transaction."""
    row = conn.execute(statements_of(conn).select(forges).where(forges.c.api_base == api_base)).first()
    return None if row is None else _reconstituted(conn, row)


class ForgeRecordStore:
    """Read-write forge adapter over the hub store."""

    def __init__(self, store: ScopedConnections) -> None:
        self._store = store

    def create(self, record: ConfiguredForge, *, change: ConfigChange) -> ConfiguredForge:
        try:
            with self._store.write("create", expect=(ForgeSlugTaken, ForgeOriginTaken, IntegrityError)) as conn:
                insert_forge(conn, record, change)
        except IntegrityError as exc:
            raise self._lost_race(record) from exc
        return record

    def update(
        self,
        record: ConfiguredForge,
        *,
        from_revision: int,
        left_slug: str | None,
        change: ConfigChange,
        transaction: LockedTransaction,
    ) -> ConfiguredForge:
        conn = connection_for(self._store, transaction, key=forge_lock(record.forge_id))
        try:
            with conn.begin_nested():
                update_forge(conn, record, from_revision, left_slug, change)
        except IntegrityError as exc:
            raise _lost_race(conn, record) from exc
        return record

    def _lost_race(self, record: ConfiguredForge) -> ForgeOriginTaken | ForgeSlugTaken:
        """The refusal for a concurrent write that took the origin or the slug first, decided by a fresh read."""
        with self._store.read("lost_race") as conn:
            return _lost_race(conn, record)

    def record_lifecycle(
        self,
        record: ConfiguredForge,
        *,
        retired: bool,
        from_revision: int,
        at: datetime,
        by: str,
        change: ConfigChange,
        transaction: LockedTransaction,
    ) -> ConfiguredForge:
        conn = connection_for(self._store, transaction, key=forge_lock(record.forge_id))
        record_forge_lifecycle(conn, record, retired=retired, from_revision=from_revision, at=at, by=by, change=change)
        return record

    def get(self, forge_id: ForgeId) -> ConfiguredForge | None:
        return self.get_many([forge_id]).get(forge_id)

    def get_many(
        self, forge_ids: list[ForgeId], *, transaction: ReadTransaction | None = None
    ) -> dict[ForgeId, ConfiguredForge]:
        if not forge_ids:
            return {}
        found: dict[ForgeId, ConfiguredForge] = {}
        with connection_in(self._store, transaction, "get_many") as conn:
            retired = _retired_ids(conn, forge_ids)
            for batch in id_batches(forge_ids):
                rows = conn.execute(self._store.select(forges).where(forges.c.forge_id.in_(batch))).all()
                found.update({ForgeId(row.forge_id): _of(row, retired=row.forge_id in retired) for row in rows})
        return found

    def list_all(self, *, include_retired: bool) -> list[ConfiguredForge]:
        with self._store.read("list_all") as conn:
            rows = conn.execute(self._store.select(forges).order_by(forges.c.slug)).all()
            retired = _retired_ids(conn)
        return [
            _of(row, retired=row.forge_id in retired) for row in rows if include_retired or row.forge_id not in retired
        ]

    def get_by_slug(self, slug: ForgeSlug) -> ConfiguredForge | None:
        with self._store.read("get_by_slug") as conn:
            row = conn.execute(self._store.select(forges).where(forges.c.slug == slug.value)).first()
            return None if row is None else _reconstituted(conn, row)

    def get_by_former_slug(self, slug: ForgeSlug) -> ConfiguredForge | None:
        left = self._store.scope_join(forge_former_slugs, forges, forge_former_slugs.c.forge_id == forges.c.forge_id)
        with self._store.read("get_by_former_slug") as conn:
            row = conn.execute(
                self._store.select(left, *forges.c).where(forge_former_slugs.c.slug == slug.value)
            ).first()
            return None if row is None else _reconstituted(conn, row)

    def get_by_api_base(self, api_base: str) -> ConfiguredForge | None:
        with self._store.read("get_by_api_base") as conn:
            return forge_holding(conn, api_base)

    def resolve(self, value: str) -> ConfiguredForge | None:
        return resolve_forge_reference(value, self)


def _reconstituted(conn: Connection, row: Row[Any]) -> ConfiguredForge:
    return _of(row, retired=row.forge_id in _retired_ids(conn, [ForgeId(row.forge_id)]))


def _of(row: Row[Any], *, retired: bool) -> ConfiguredForge:
    return ConfiguredForge(
        forge_id=ForgeId(row.forge_id),
        slug=row.slug,
        name=row.name,
        kind=row.kind,
        fields=ForgeFields(
            api_base=row.api_base,
            web_base=row.web_base,
            rate_reserve_watching_pct=row.rate_reserve_watching_pct,
            rate_reserve_sweeping_pct=row.rate_reserve_sweeping_pct,
            attempt_timeout_seconds=row.attempt_timeout_seconds,
            retry_delays_seconds=None
            if row.retry_delays_seconds is None
            else tuple(float(delay) for delay in json.loads(row.retry_delays_seconds)),
        ),
        revision=row.revision,
        created_at=row.created_at,
        created_by=row.created_by,
        retired=retired,
    )


_forge_store_conforms: type[IWriteForgeRepository] = ForgeRecordStore
