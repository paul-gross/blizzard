"""The narrowed read: the predicate each tenant-owned table's declared ``reach`` adds when a store scope names a set of
projects, and the check that a statement carries it.

:class:`~winter_fleet.hub.store.scoped.ScopedStatements` adds :func:`reach_predicate` beside ``tenant_id`` for every
tenant-owned table a ``select``, ``exists``, or ``scope_join`` names, and nothing on a scope that covers every project:

- ``project``: ``t.project_id IN (…)``;
- ``chunk``, :class:`~winter_fleet.hub.store.table_reach.Parent`: ``EXISTS`` the row the column names, under that row's
  own predicate — a ``chunk`` is a ``Parent`` on ``chunks`` through ``chunk_id``;
- ``linked``: ``EXISTS`` a standing link from one of the projects to the work source or repository the row names — a
  link row whose newest fact, the one with no later ``id``, reads linked;
- ``shared``: none;
- ``tenant``, and a table that declares no reach: ``FALSE``.

Each predicate — each ``EXISTS`` of a two-parent one apart, so flattening a conjunction cannot drop its mark — is marked
with the table it narrows, so :func:`unpredicated_tables` can tell a narrowed statement that
names a table without its predicate in the ``SELECT`` that renders it. A narrowed scope reads only:
:class:`NarrowedWrite` refuses a write on one."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy import ColumnElement, Table
from sqlalchemy.sql import ClauseElement, FromClause, Insert, Join, operators
from sqlalchemy.sql.elements import AsBoolean, BooleanClauseList, Grouping

from winter_fleet.foundation.store.key_scoping import base_table
from winter_fleet.foundation.store.statement_guard import KeyedStatementGuard, Walk
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.table_reach import Parent, Reach, reach_of
from winter_fleet.hub.tenancy import AllProjects, StoreScope

#: The annotation key that marks a reach predicate with the table (or alias) it narrows and which of its parts it is.
_NARROWS = "blizzard_narrows"

#: The tables whose reach predicate has no index to use — no key or index led by the predicate's column, alone or after
#: ``tenant_id``, on the table the predicate filters — each with why. The revision that adds roles and grants indexes
#: each one and empties this list.
UNINDEXED_REACH: dict[str, str] = {
    "project_former_slugs": "its only key is (tenant_id, slug)",
    "work_item_runs": "its indexes lead with tenant_id alone or tenant_id and chore_id",
    "work_items": "its indexes lead with tenant_id and source",
}

#: The link table each ``linked`` row reaches a project through, and the facts a link stands by, by the column naming
#: the linked record.
_LINKS: tuple[tuple[str, Table, Table], ...] = (
    ("work_source_id", s.project_source_links, s.project_source_link_facts),
    ("repository_id", s.project_repository_links, s.project_repository_link_facts),
)


class NarrowedWrite(RuntimeError):
    """Raised when a store scope narrowed to a set of projects is asked for a write: a narrowed scope only reads."""

    def __init__(self, scope: StoreScope) -> None:
        super().__init__(f"a scope of tenant {scope.tenant} narrowed to projects takes no write")
        self.scope = scope


def narrowed_projects(scope: StoreScope) -> list[str] | None:
    """The projects ``scope`` narrows to, in order, or ``None`` when it covers every project."""
    return None if isinstance(scope.projects, AllProjects) else sorted(scope.projects)


def linked_through(table: Table) -> tuple[str, Table, Table]:
    """The column of ``linked`` ``table`` naming its linked record, the link table a project names it through, and the
    facts that link stands by."""
    for column, links, facts in _LINKS:
        if column in table.c:
            return column, links, facts
    raise LookupError(f"{table.name} names no work source or repository to reach a project through")


def reach_predicate(leaf: FromClause, scope: StoreScope) -> ColumnElement[bool] | None:
    """The predicate narrowing ``leaf`` — a tenant-owned table or an alias of one — to ``scope``'s projects; ``None``
    when ``scope`` covers every project or ``leaf``'s rows are every project's alike."""
    table = base_table(leaf)
    projects = narrowed_projects(scope)
    if table is None or projects is None:
        return None
    reach = reach_of(table) if isinstance(table, Table) else None
    parts = _parts(leaf, table, reach, scope, projects)
    if not parts:
        return None
    marked = [part._annotate({_NARROWS: (leaf, index)}) for index, part in enumerate(parts)]  # pyright: ignore[reportPrivateUsage]  # Marks each part for the guard.
    return marked[0] if len(marked) == 1 else sa.and_(*marked)


def _parts(
    leaf: FromClause, table: Any, reach: Reach | None, scope: StoreScope, projects: list[str]
) -> list[ColumnElement[bool]]:
    """The conjuncts of ``leaf``'s predicate, each marked apart: one, or one per parent of a two-parent reach."""
    match reach:
        case "shared":
            return []
        case "project":
            return [leaf.c.project_id.in_(projects)]
        case "chunk":
            return [_through(leaf, table, Parent("chunk_id", s.chunks), scope)]
        case Parent():
            return [_through(leaf, table, reach, scope)]
        case tuple():
            return [_through(leaf, table, parent, scope) for parent in reach]
        case "linked":
            return [_standing_link(leaf, table, scope)]
        case _:  # "tenant", or no reach declared: a narrowed read never returns the row
            return [sa.false()]


def _part_count(leaf: FromClause) -> int:
    """How many marked parts ``leaf``'s predicate has."""
    table = base_table(leaf)
    reach = reach_of(table) if isinstance(table, Table) else None
    return len(reach) if isinstance(reach, tuple) else 1


def _standing_link(leaf: FromClause, table: Table, scope: StoreScope) -> ColumnElement[bool]:
    """``EXISTS`` a link from one of ``scope``'s projects to the record ``leaf`` names whose newest fact — the one no
    later ``id`` follows — reads linked; each table under its own predicate."""
    column, links, facts = linked_through(table)
    link, fact, later = links.alias(), facts.alias(), facts.alias()
    one: ColumnElement[int] = sa.literal_column("1")
    superseded = _where_own(
        later,
        scope,
        [
            later.c.project_id == fact.c.project_id,
            later.c[column] == fact.c[column],
            later.c.id > fact.c.id,
        ],
    )
    standing = _where_own(
        fact,
        scope,
        [
            fact.c.project_id == link.c.project_id,
            fact.c[column] == link.c[column],
            fact.c.linked.is_(True),
            ~sa.exists(sa.select(one).select_from(later).where(*superseded)),
        ],
    )
    criteria = _where_own(
        link, scope, [link.c[column] == leaf.c[column], sa.exists(sa.select(one).select_from(fact).where(*standing))]
    )
    return sa.exists(sa.select(one).select_from(link).where(*criteria))


def _where_own(row: FromClause, scope: StoreScope, criteria: list[ColumnElement[bool]]) -> list[ColumnElement[bool]]:
    """``criteria`` on a ``row`` of ``scope``'s tenant, under that row's own predicate."""
    own = reach_predicate(row, scope)
    return [row.c.tenant_id == scope.tenant, *criteria, *([] if own is None else [own])]


def _through(leaf: FromClause, table: Table, parent: Parent, scope: StoreScope) -> ColumnElement[bool]:
    return _exists_in(parent.table.alias(), parent.parent_key(table), leaf.c[parent.column], scope)


def _exists_in(row: FromClause, key: str, value: ColumnElement[Any], scope: StoreScope) -> ColumnElement[bool]:
    """``EXISTS`` a ``row`` of ``scope``'s tenant whose ``key`` is ``value``, under that row's own predicate."""
    criteria = _where_own(row, scope, [row.c[key] == value])
    one: ColumnElement[int] = sa.literal_column("1")
    return sa.exists(sa.select(one).select_from(row).where(*criteria))


def _narrowed_leaf(leaf: FromClause) -> bool:
    """Whether ``leaf`` is a tenant-owned table of ``schema.metadata`` (or an alias of one) a narrowed read must
    predicate."""
    table = base_table(leaf)
    if not isinstance(table, Table) or table.metadata is not s.metadata or table.name in s.GLOBAL_TABLES:
        return False
    return "tenant_id" in table.c and reach_of(table) != "shared"


def _marks(condition: ClauseElement | None) -> Iterator[tuple[object, int]]:
    """The leaves, with the part, the reach predicates among ``condition``'s conjuncts narrow — a ``FALSE`` one wrapped
    as a boolean included."""
    if condition is None:
        return
    narrows = condition._annotations.get(_NARROWS)  # pyright: ignore[reportPrivateUsage]  # The guard's mark.
    if narrows is not None:
        yield narrows
    if isinstance(condition, Grouping | AsBoolean):
        yield from _marks(condition.element)  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]  # SQLAlchemy types Grouping.element unparameterized.
    elif isinstance(condition, BooleanClauseList) and condition.operator is operators.and_:
        for clause in condition.clauses:
            yield from _marks(clause)


def _filtered(from_: FromClause, conditions: list[tuple[ClauseElement | None, list[FromClause]]]) -> list[FromClause]:
    """The leaves of ``from_``, adding each join's ``ON`` to ``conditions`` with the leaves it filters: both sides of an
    inner join, the right side of a left outer join, neither of a full join."""
    if not isinstance(from_, Join):
        return [from_]
    left = _filtered(from_.left, conditions)
    right = _filtered(from_.right, conditions)
    filters = [] if from_.full else right if from_.isouter else [*left, *right]
    conditions.append((from_.onclause, filters))
    return [*left, *right]


class _NarrowedWalk(Walk):
    """The tenant guard's walk, judging reach instead of ``tenant_id``: each ``SELECT`` — nested ones included, as the
    compiler renders and correlates them — must carry, in a condition filtering it, the reach predicate of every
    tenant-owned table it renders in its own ``FROM``. A predicate in another ``SELECT`` — a union arm, a subquery —
    narrows only that ``SELECT``'s use of the table."""

    def _check_insert(self, insert: Insert) -> None:
        """A narrowed scope refuses every write before this walk sees it."""

    def _require_pins(
        self,
        froms: Sequence[FromClause],
        extra: Sequence[FromClause],
        where: ClauseElement | None,
        enclosing: Any,
        verb: str,
    ) -> None:
        conditions: list[tuple[ClauseElement | None, list[FromClause]]] = []
        leaves = [leaf for from_ in [*froms, *extra] for leaf in _filtered(from_, conditions)]
        conditions.append((where, leaves))
        marked = {
            (id(narrows), part)
            for clause, filters in conditions
            for narrows, part in _marks(clause)
            if any(narrows is leaf for leaf in filters)
        }
        self.violations.extend(
            f"narrowed read names {_name(leaf)} without its reach predicate"
            for leaf in leaves
            if _narrowed_leaf(leaf) and any((id(leaf), part) not in marked for part in range(_part_count(leaf)))
        )


def unpredicated_tables(statement: ClauseElement, guard: KeyedStatementGuard) -> list[str]:
    """Each use of a table a statement issued on a narrowed scope names without the predicate its reach declares, judged
    over ``guard``'s walk of the statement."""
    walk = _NarrowedWalk(guard, frozenset())
    walk.walk(statement)
    return sorted(set(walk.violations))


def _name(leaf: FromClause) -> str:
    table = base_table(leaf)
    return str(leaf) if table is None else table.name
