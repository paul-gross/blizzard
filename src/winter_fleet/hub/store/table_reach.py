"""How a project is reached from a tenant-owned table — the ``reach`` every one declares in its ``info``.

``src/winter_fleet/hub/store/schema.py`` declares it once per table, and
``src/winter_fleet/hub/store/narrowing.py`` turns it into the predicate a read narrowed to a set of projects adds:

- ``"project"``: the row's own ``project_id``; a null one is the tenant's;
- ``"chunk"``: the project of the chunk ``chunk_id`` names; a null one is the tenant's;
- :class:`Parent`: through the row a column names, under that row's own reach — one parent may hang from another;
- a tuple of :class:`Parent`: through every one of them, as a dependency is reached through both its chunks;
- ``"linked"``: a work source or repository a project links, and what hangs from one;
- ``"shared"``: every project's alike — graphs, urgencies, and the tenant's settings;
- ``"tenant"``: the tenant's alone, which a narrowed read never returns.

This module knows no table of its own, so the schema can import it."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from sqlalchemy import Table

REACH_KEY = "reach"

type ReachKind = Literal["project", "chunk", "linked", "shared", "tenant"]


@dataclass(frozen=True, eq=False)
class Parent:
    """Reached through the row of ``table`` that ``column`` names, under that row's own reach.

    ``key`` is the column of ``table`` the value matches: the target of ``column``'s foreign key by default, else the
    column of the same name — a column that names its parent without a foreign key."""

    column: str
    table: Table
    key: str | None = None

    def parent_key(self, child: Table) -> str:
        """The column of :attr:`table` that ``child``'s :attr:`column` names."""
        if self.key is not None:
            return self.key
        for fk in child.c[self.column].foreign_keys:
            if fk.column.table is self.table:
                return fk.column.name
        return self.column


type TableReach = ReachKind | Parent | tuple[Parent, ...]


def reach_of(table: Table) -> TableReach | None:
    """``table``'s declared reach, or ``None`` when it declares none."""
    return table.info.get(REACH_KEY)
