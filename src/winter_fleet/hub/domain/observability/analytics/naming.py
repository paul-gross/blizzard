"""The one ``by_name`` rule every id-keyed analytics rollup folds under: rows minted apart
group by the names they resolve to, never by their ids (``canon:one-owner``)."""

from __future__ import annotations

from collections.abc import Callable, Iterable

#: A row's fold identity: its graph name, its node name, and the key the folded row carries.
NameKey = tuple[str | None, str | None, str]


def name_key(key: str, graph_name: str | None, node_name: str | None) -> NameKey:
    """A node row folds under ``<graph_name>/<node_name>``, a graph row (no ``node_name``) under
    ``graph_name``, and a row whose names are unresolved passes through under its own ``key``."""
    if graph_name is None:
        return (None, None, key)
    if node_name is None:
        return (graph_name, None, graph_name)
    return (graph_name, node_name, f"{graph_name}/{node_name}")


def group_by_name[R](
    rows: Iterable[R], names: Callable[[R], tuple[str, str | None, str | None]]
) -> dict[NameKey, list[R]]:
    """``rows`` grouped by :func:`name_key` of ``names(row)`` — ``(key, graph_name, node_name)`` —
    in first-seen order; each caller sums its own measures over a group."""
    groups: dict[NameKey, list[R]] = {}
    for row in rows:
        groups.setdefault(name_key(*names(row)), []).append(row)
    return groups
