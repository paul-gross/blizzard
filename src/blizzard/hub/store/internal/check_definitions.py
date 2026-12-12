"""Tenant-scoped named commands. The plan sees all active targets in a single statement."""

from __future__ import annotations

import json
from dataclasses import asdict
from typing import Any, cast

from sqlalchemy import ColumnElement, Connection, Select, Table, func

from blizzard.foundation.check_definitions import CheckScope
from blizzard.hub.domain.config.changes import ConfigChange
from blizzard.hub.domain.config.check_definitions import (
    CheckConfigurationError,
    CheckNotFound,
    CheckOwner,
    Collection,
    Definition,
    InvalidCheck,
    IWriteCheckRepository,
    ProjectChecks,
    RepositoryChecks,
    StaleChecks,
    collection,
)
from blizzard.hub.domain.kernel.transactions import ReadTransaction, Transaction

# Appends the config audit record on the caller's connection, atomically with the write.
# ast-grep-ignore: bzh:hub-store-adapter-imports
from blizzard.hub.store.internal.config_change_store import append_change
from blizzard.hub.store.internal.newest_fact import newest_retired_select
from blizzard.hub.store.schema import (
    project_repository_link_facts as facts,
)
from blizzard.hub.store.schema import (
    project_repository_links as links,
)
from blizzard.hub.store.schema import (
    projects,
    repositories,
    repository_lifecycle_facts,
)
from blizzard.hub.store.scoped import ScopedConnections, ScopedStatements, statements_of
from blizzard.hub.store.transactions import connection_for, connection_in


def _decode(raw: str) -> tuple[Definition, ...]:
    try:
        items = json.loads(raw)
        if not isinstance(items, list):
            raise CheckConfigurationError
        values = cast(list[dict[str, Any]], items)
        if any(not isinstance(item["command"], str) for item in values):
            raise CheckConfigurationError
        rows = tuple(Definition(**item) for item in values)
        if len({row.slug for row in rows}) != len(rows):
            raise CheckConfigurationError
        return rows
    except (KeyError, ValueError, TypeError, InvalidCheck) as exc:
        raise CheckConfigurationError from exc


def _view(scope: CheckScope, revision: int, local: str, base: str = "[]") -> Collection:
    try:
        return collection(scope, revision, _decode(local), _decode(base))
    except InvalidCheck as exc:
        raise CheckConfigurationError from exc


def _active(stmts: ScopedStatements) -> ColumnElement[bool]:
    retired = newest_retired_select(stmts, repository_lifecycle_facts, repository_lifecycle_facts.c.repository_id)
    return repositories.c.repository_id.not_in(retired)


def _linked(stmts: ScopedStatements) -> ColumnElement[bool]:
    return (
        stmts.select(facts, facts.c.linked)
        .where(facts.c.project_id == links.c.project_id, facts.c.repository_id == links.c.repository_id)
        .order_by(facts.c.id.desc())
        .limit(1)
        .scalar_subquery()
        .is_(True)
    )


def _snapshot(stmts: ScopedStatements, project_id: str) -> Select[Any]:
    active = stmts.scope_join(links, repositories, links.c.repository_id == repositories.c.repository_id)
    targets = (
        stmts.select(
            active,
            links.c.project_id,
            repositories.c.repository_id,
            repositories.c.slug,
            repositories.c.name,
            repositories.c.forge_id,
            repositories.c.owner,
            repositories.c.repo,
            func.coalesce(links.c.base_branch, repositories.c.base_branch).label("branch"),
            links.c.base_branch.is_(None).label("inherited"),
            repositories.c.check_definitions.label("defaults"),
            repositories.c.history,
            links.c.check_definitions.label("local"),
            links.c.checks_revision,
        )
        .where(links.c.project_id == project_id, _active(stmts), _linked(stmts))
        .subquery()
    )
    joined = stmts.scope_join(projects, targets, projects.c.project_id == targets.c.project_id, isouter=True)
    return (
        stmts.select(joined, projects.c.check_definitions.label("workspace"), targets)
        .where(projects.c.project_id == project_id)
        .order_by(targets.c.slug, targets.c.repository_id)
    )


def _key(owner: CheckOwner) -> tuple[Table, ColumnElement[bool]]:
    if owner.scope() == "repository":
        return repositories, repositories.c.repository_id == owner.repository_id
    if owner.scope() == "workspace":
        return projects, projects.c.project_id == owner.project_id
    return links, (links.c.project_id == owner.project_id) & (links.c.repository_id == owner.repository_id)


def _read(conn: Connection, owner: CheckOwner) -> Collection:
    stmts = statements_of(conn)
    table, key = _key(owner)
    columns = (table.c.checks_revision, table.c.check_definitions)
    if table is links:
        joined = stmts.scope_join(links, repositories, links.c.repository_id == repositories.c.repository_id)
        joined = stmts.scope_join(joined, projects, links.c.project_id == projects.c.project_id)
        query = stmts.select(joined, *columns, repositories.c.check_definitions).where(_active(stmts), _linked(stmts))
    else:
        query = stmts.select(table, *columns)
        if table is repositories:
            query = query.where(_active(stmts))
    row = conn.execute(query.where(key)).one_or_none()
    if row is None:
        raise CheckNotFound
    return _view(owner.scope(), row[0], row[1], row[2] if table is links else "[]")


class CheckDefinitionStore:
    def __init__(self, store: ScopedConnections) -> None:
        self._store = store

    def for_project(self, project_id: str, tx: ReadTransaction | None = None) -> ProjectChecks:
        with connection_in(self._store, tx, "project_checks") as conn:
            rows = conn.execute(_snapshot(statements_of(conn), project_id)).all()
        if not rows:
            raise CheckNotFound
        workspace = _view("workspace", 0, rows[0].workspace)
        targets = tuple(
            RepositoryChecks(
                row.repository_id,
                row.slug,
                row.name,
                row.forge_id,
                row.owner,
                row.repo,
                row.branch,
                row.inherited,
                _view("link", row.checks_revision, row.local, row.defaults).effective,
                row.history,
            )
            for row in rows
            if row.repository_id is not None
        )
        return ProjectChecks(workspace.effective, targets)

    def get(self, owner: CheckOwner) -> Collection:
        with self._store.read("get_checks") as conn:
            return _read(conn, owner)

    def for_update(self, owner: CheckOwner, transaction: Transaction) -> Collection:
        conn = connection_for(self._store, transaction)
        table, key = _key(owner)
        conn.execute(statements_of(conn).update(table).where(key).values(checks_revision=table.c.checks_revision))
        return _read(conn, owner)

    def replace_local(
        self,
        owner: CheckOwner,
        revision: int,
        rows: tuple[Definition, ...],
        change: ConfigChange,
        transaction: Transaction,
    ) -> Collection:
        conn = connection_for(self._store, transaction)
        table, key = _key(owner)
        result = conn.execute(
            statements_of(conn)
            .update(table)
            .where(key, table.c.checks_revision == revision)
            .values(check_definitions=json.dumps([asdict(row) for row in rows]), checks_revision=change.revision)
        )
        current = _read(conn, owner)
        if result.rowcount != 1:
            raise StaleChecks(current.revision)
        append_change(conn, change)
        return current


_check_store_conforms: type[IWriteCheckRepository] = CheckDefinitionStore
