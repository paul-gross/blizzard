"""The ``chunks`` hub-step predicate (package-private, ``bzh:facts-not-status``).

:func:`standing_at_hub_step` is the SQL prefilter for "the chunk may derive ``delivering``": some movement fact —
a transition's ``to_node_id``, a migration's ``landed_node_id``, or a restart's ``to_node_id`` — lands the chunk on a
node whose executor is ``hub``, and no movement fact in any family is strictly newer, ranked by ``(recorded_at,
epoch)``. It mirrors the movement :meth:`~winter_fleet.hub.domain.chunk.model.ChunkFacts.latest_movement` ranks newest.

It is sound, not exact: it never drops a chunk whose newest movement lands on a hub node, and it keeps a chunk whose
movements tie exactly on ``(recorded_at, epoch)`` across families, since the derivation orders that tie by fact kind.
Chunks the status ladder places above ``delivering`` — paused, awaiting a person — are kept too; the derivation drops
them. Every table and ``EXISTS`` is built through the caller's :class:`ScopedStatements`, so no other tenant's
facts leak in."""

from __future__ import annotations

from sqlalchemy import ColumnElement, FromClause, Table, and_, or_

from winter_fleet.foundation.node_steps import Executor
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.scoped import ScopedStatements

# Each movement family: its table, and the columns naming the graph and node it lands the chunk on.
_FAMILIES: tuple[tuple[Table, str, str], ...] = (
    (s.transitions, "graph_id", "to_node_id"),
    (s.chunk_migrations, "to_graph_id", "landed_node_id"),
    (s.chunk_restarts, "graph_id", "to_node_id"),
)


def _newer(row: FromClause, than: FromClause) -> ColumnElement[bool]:
    return or_(
        row.c.recorded_at > than.c.recorded_at,
        and_(row.c.recorded_at == than.c.recorded_at, row.c.epoch > than.c.epoch),
    )


def standing_at_hub_step(stmts: ScopedStatements) -> ColumnElement[bool]:
    """The chunks, correlated to ``chunks``, that may stand at a hub step — see the module docstring."""
    chunk_id = s.chunks.c.chunk_id
    arms: list[ColumnElement[bool]] = []
    for table, graph_column, node_column in _FAMILIES:
        landing = table.alias(f"hub_landing_{table.name}")
        node = s.graph_nodes.alias(f"hub_landing_node_{table.name}")
        newer = [
            stmts.exists(
                other := family.alias(f"newer_{family.name}_than_{table.name}"),
                other.c.chunk_id == landing.c.chunk_id,
                _newer(other, landing),
            )
            for family, _, _ in _FAMILIES
        ]
        arms.append(
            stmts.exists(
                landing,
                landing.c.chunk_id == chunk_id,
                stmts.exists(
                    node,
                    node.c.graph_id == landing.c[graph_column],
                    node.c.node_id == landing.c[node_column],
                    node.c.executor == Executor.HUB.value,
                ),
                ~or_(*newer),
            )
        )
    return or_(*arms)
