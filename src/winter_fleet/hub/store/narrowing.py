"""The narrowed read: the predicate each tenant-owned table's declared ``reach`` adds when a store scope names a set of
projects, and the check that a statement carries it.

:class:`~winter_fleet.hub.store.scoped.ScopedStatements` adds :func:`reach_predicate` beside ``tenant_id`` for every
tenant-owned table a ``select``, ``exists``, or ``scope_join`` names, and nothing on a scope that covers every project:

- ``project``: ``t.project_id IN (…)``;
- ``chunk``, :class:`~winter_fleet.hub.store.table_reach.Parent`: ``EXISTS`` the row the column names, under that row's
  own predicate — a ``chunk`` is a ``Parent`` on ``chunks`` through ``chunk_id``;
- ``linked``: ``EXISTS`` a standing link from one of the projects to the work source or repository the row names;
- ``shared``: none;
- ``tenant``, and a table that declares no reach: ``FALSE``.

Each predicate is marked with the table it narrows, so :func:`unpredicated_tables` can tell a narrowed statement that
names a table without its predicate. A narrowed scope reads only: :class:`NarrowedWrite` refuses a write on one."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import sqlalchemy as sa
from sqlalchemy import ColumnElement, Table
from sqlalchemy.sql import Alias, ClauseElement, FromClause, TableClause
from sqlalchemy.sql.elements import ColumnClause

from winter_fleet.foundation.store.key_scoping import base_table
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.table_reach import Parent, Reach, reach_of
from winter_fleet.hub.tenancy import AllProjects, StoreScope

#: The annotation key that marks a reach predicate with the table (or alias) it narrows.
_NARROWS = "blizzard_narrows"

#: The tables whose reach predicate has no index to use — no key or index led by the predicate's column, alone or after
#: ``tenant_id``, on the table the predicate filters — each with why. The revision that adds roles and grants indexes
#: each one and empties this list.
UNINDEXED_REACH: dict[str, str] = {
    "project_former_slugs": "its only key is (tenant_id, slug)",
    "work_item_runs": "its indexes lead with tenant_id alone or tenant_id and chore_id",
    "work_items": "its indexes lead with tenant_id and source",
}

#: The link table each ``linked`` row reaches a project through, by the column naming the linked record.
_LINKS: tuple[tuple[str, Table], ...] = (
    ("work_source_id", s.project_source_links),
    ("repository_id", s.project_repository_links),
)


class NarrowedWrite(RuntimeError):
    """Raised when a store scope narrowed to a set of projects is asked for a write: a narrowed scope only reads."""

    def __init__(self, scope: StoreScope) -> None:
        super().__init__(f"a scope of tenant {scope.tenant} narrowed to projects takes no write")
        self.scope = scope


def narrowed_projects(scope: StoreScope) -> list[str] | None:
    """The projects ``scope`` narrows to, in order, or ``None`` when it covers every project."""
    return None if isinstance(scope.projects, AllProjects) else sorted(scope.projects)


def linked_through(table: Table) -> tuple[str, Table]:
    """The column of ``linked`` ``table`` naming its linked record, and the link table a project names it through."""
    for column, links in _LINKS:
        if column in table.c:
            return column, links
    raise LookupError(f"{table.name} names no work source or repository to reach a project through")


def reach_predicate(leaf: FromClause, scope: StoreScope) -> ColumnElement[bool] | None:
    """The predicate narrowing ``leaf`` — a tenant-owned table or an alias of one — to ``scope``'s projects; ``None``
    when ``scope`` covers every project or ``leaf``'s rows are every project's alike."""
    table = base_table(leaf)
    projects = narrowed_projects(scope)
    if table is None or projects is None:
        return None
    reach = reach_of(table) if isinstance(table, Table) else None
    predicate = _predicate(leaf, table, reach, scope, projects)
    return None if predicate is None else predicate._annotate({_NARROWS: leaf})  # pyright: ignore[reportPrivateUsage]  # Marks the predicate for the guard.


def _predicate(
    leaf: FromClause, table: Any, reach: Reach | None, scope: StoreScope, projects: list[str]
) -> ColumnElement[bool] | None:
    match reach:
        case "shared":
            return None
        case "project":
            return leaf.c.project_id.in_(projects)
        case "chunk":
            return _through(leaf, table, Parent("chunk_id", s.chunks), scope)
        case Parent():
            return _through(leaf, table, reach, scope)
        case tuple():
            return sa.and_(*(_through(leaf, table, parent, scope) for parent in reach))
        case "linked":
            column, links = linked_through(table)
            return _exists_in(links.alias(), column, leaf.c[column], scope)
        case _:  # "tenant", or no reach declared: a narrowed read never returns the row
            return sa.false()


def _through(leaf: FromClause, table: Table, parent: Parent, scope: StoreScope) -> ColumnElement[bool]:
    return _exists_in(parent.table.alias(), parent.parent_key(table), leaf.c[parent.column], scope)


def _exists_in(row: FromClause, key: str, value: ColumnElement[Any], scope: StoreScope) -> ColumnElement[bool]:
    """``EXISTS`` a ``row`` of ``scope``'s tenant whose ``key`` is ``value``, under that row's own predicate."""
    criteria: list[ColumnElement[bool]] = [row.c.tenant_id == scope.tenant, row.c[key] == value]
    own = reach_predicate(row, scope)
    if own is not None:
        criteria.append(own)
    one: ColumnElement[int] = sa.literal_column("1")
    return sa.exists(sa.select(one).select_from(row).where(*criteria))


def _narrowed_leaf(element: ClauseElement) -> FromClause | None:
    """The tenant-owned table of ``schema.metadata`` (or the alias of one) ``element`` is or names a column of, when a
    narrowed read must predicate it."""
    candidate = element.table if isinstance(element, ColumnClause) else element
    if not isinstance(candidate, FromClause):
        return None
    table = base_table(candidate)
    if not isinstance(table, Table) or table.metadata is not s.metadata or table.name in s.GLOBAL_TABLES:
        return None
    if "tenant_id" not in table.c or reach_of(table) == "shared":
        return None
    return candidate


def _elements(statement: ClauseElement) -> Iterator[ClauseElement]:
    """Every element of ``statement``, not descending from an alias of a table into the table it names, which the
    statement renders only as the alias."""
    stack = [statement]
    while stack:
        element = stack.pop()
        yield element
        if not (isinstance(element, Alias) and isinstance(element.element, TableClause)):
            stack.extend(element.get_children())


def unpredicated_tables(statement: ClauseElement) -> list[str]:
    """Each table a statement issued on a narrowed scope names without the predicate its reach declares."""
    marked: set[int] = set()
    named: dict[int, FromClause] = {}
    for element in _elements(statement):
        narrows = element._annotations.get(_NARROWS)  # pyright: ignore[reportPrivateUsage]  # The guard's mark.
        if narrows is not None:
            marked.add(id(narrows))
        leaf = _narrowed_leaf(element)
        if leaf is not None:
            named[id(leaf)] = leaf
    return sorted(
        f"narrowed read names {_name(leaf)} without its reach predicate"
        for key, leaf in named.items()
        if key not in marked
    )


def _name(leaf: FromClause) -> str:
    table = base_table(leaf)
    return str(leaf) if table is None else table.name
