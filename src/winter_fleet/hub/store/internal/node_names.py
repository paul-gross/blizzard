"""The node-name lookup's one prose home (`bzh:one-prose-home`) — a node id's own name and its graph's,
as correlated columns and as a batch statement, shared by the analytics event query seam
(``src/winter_fleet/hub/store/internal/analytics_event_query_store.py``) and the operational analytics seam
(``src/winter_fleet/hub/store/internal/analytics_operational_store.py``)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy import Select

from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.scoped import ScopedStatements


def node_name_columns(stmts: ScopedStatements, node_id: Any) -> tuple[Any, Any]:
    """Scalar lookups of a node's graph name and its own name by primary key, correlated to
    ``node_id`` — null where the id no longer resolves. Scalar subqueries, not joins:
    ``tests/component/hub/store/internal/test_chunk_fact_table_indexes.py`` pins the
    ``spend_by_node_stmt`` plan."""
    gn, g = s.graph_nodes, s.graphs
    graph_name = (
        stmts.select(stmts.scope_join(g, gn, g.c.graph_id == gn.c.graph_id), g.c.name)
        .where(gn.c.node_id == node_id)
        .scalar_subquery()
    )
    node_name = stmts.select(gn, gn.c.name).where(gn.c.node_id == node_id).scalar_subquery()
    return graph_name, node_name


def node_names_stmt(stmts: ScopedStatements, node_ids: Sequence[str]) -> Select[Any]:
    """Each of ``node_ids``' own name and its graph's, by primary key — an id that no longer
    resolves returns no row."""
    gn, g = s.graph_nodes, s.graphs
    joined = stmts.scope_join(gn, g, gn.c.graph_id == g.c.graph_id)
    return stmts.select(joined, gn.c.node_id, gn.c.name.label("node_name"), g.c.name.label("graph_name")).where(
        gn.c.node_id.in_(node_ids)
    )
