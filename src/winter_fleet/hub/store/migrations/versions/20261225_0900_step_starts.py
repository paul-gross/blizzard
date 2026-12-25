"""step starts — one row per chunk visit, its live row backfilled for each chunk standing at a node a worker takes.
Each step inspects the store first and backfills in ``_BATCH`` batches, so a stopped run reruns to the unbroken end.

Revision ID: 20261225_0900_step_starts
Revises: 20261224_0900_roles_and_grants
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence

import sqlalchemy as sa
from alembic import op
from alembic.operations import Operations

revision: str = "20261225_0900_step_starts"
down_revision: str | None = "20261224_0900_roles_and_grants"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Rows one batch writes at most.
_BATCH = 500

_TABLE = "step_starts"
_LIVE_INDEX = "uq_step_starts_tenant_chunk_live"

#: The live-row backfill, in batches of ``_BATCH``; :func:`_backfill` names the rows it writes.
_BACKFILL = sa.text(
    "INSERT INTO step_starts (start_id, tenant_id, chunk_id, node_id, entered_by, user_id, started_at, ended_at)"
    " WITH mv AS ("
    " SELECT t.chunk_id, t.to_node_id AS node_id, t.recorded_at AS at, t.epoch, 0 AS rnk,"
    " 'transition:' || t.transition_id AS ref FROM transitions t"
    " UNION ALL"
    " SELECT m.chunk_id, COALESCE(m.landed_node_id, mg.entry_node_id), m.recorded_at, m.epoch, 1,"
    " 'migration:' || m.migration_id FROM chunk_migrations m LEFT JOIN graphs mg ON mg.graph_id = m.to_graph_id"
    " UNION ALL"
    " SELECT r.chunk_id, r.to_node_id, r.recorded_at, r.epoch, 2, 'restart:' || CAST(r.id AS VARCHAR)"
    " FROM chunk_restarts r"
    "), cur AS ("
    " SELECT mv.chunk_id, mv.node_id, mv.at, mv.ref FROM mv WHERE NOT EXISTS (SELECT 1 FROM mv n"
    " WHERE n.chunk_id = mv.chunk_id AND (n.at > mv.at OR (n.at = mv.at AND (n.epoch > mv.epoch"
    " OR (n.epoch = mv.epoch AND (n.rnk > mv.rnk OR (n.rnk = mv.rnk AND n.ref > mv.ref)))))))"
    "), live AS ("
    " SELECT rc.chunk_id, rc.route_id, rc.created_at FROM route_created rc"
    " WHERE NOT EXISTS (SELECT 1 FROM route_created n WHERE n.chunk_id = rc.chunk_id"
    " AND (n.created_at > rc.created_at OR (n.created_at = rc.created_at AND n.seq > rc.seq)))"
    " AND NOT EXISTS (SELECT 1 FROM route_released x WHERE x.chunk_id = rc.chunk_id"
    " AND (x.released_at > rc.created_at OR (x.released_at = rc.created_at AND x.seq > rc.seq)))"
    "), rel AS ("
    " SELECT chunk_id, MAX(released_at) AS released_at FROM route_released GROUP BY chunk_id"
    "), pos AS ("
    " SELECT c.chunk_id, c.tenant_id, c.minted_at, COALESCE(cur.node_id, g.entry_node_id) AS node_id,"
    " cur.at AS moved_at, cur.ref AS moved_ref, live.route_id, live.created_at AS claimed_at,"
    " rel.released_at"
    " FROM chunks c JOIN graphs g ON g.graph_id = c.graph_id"
    " LEFT JOIN cur ON cur.chunk_id = c.chunk_id"
    " LEFT JOIN live ON live.chunk_id = c.chunk_id"
    " LEFT JOIN rel ON rel.chunk_id = c.chunk_id"
    " WHERE NOT EXISTS (SELECT 1 FROM chunk_completed d WHERE d.chunk_id = c.chunk_id)"
    " AND NOT EXISTS (SELECT 1 FROM chunk_stopped d WHERE d.chunk_id = c.chunk_id)"
    " AND NOT EXISTS (SELECT 1 FROM chunk_deleted d WHERE d.chunk_id = c.chunk_id)"
    " AND NOT EXISTS (SELECT 1 FROM chunk_grouped d WHERE d.chunk_id = c.chunk_id)"
    " AND NOT EXISTS (SELECT 1 FROM step_starts ss WHERE ss.chunk_id = c.chunk_id AND ss.ended_at IS NULL)"
    ")"
    " SELECT 'sst_' || p.chunk_id, p.tenant_id, p.chunk_id, p.node_id,"
    " CASE WHEN p.route_id IS NOT NULL AND (p.moved_at IS NULL OR p.claimed_at > p.moved_at)"
    " THEN 'claim:' || p.route_id WHEN p.moved_ref IS NOT NULL THEN p.moved_ref"
    " ELSE 'minted:' || p.chunk_id END,"
    " NULL,"
    " CASE WHEN p.route_id IS NOT NULL AND (p.moved_at IS NULL OR p.claimed_at > p.moved_at)"
    " THEN p.claimed_at WHEN p.moved_ref IS NOT NULL THEN p.moved_at ELSE p.minted_at END,"
    " NULL"
    " FROM pos p JOIN graph_nodes gn ON gn.node_id = p.node_id"
    " WHERE gn.judged_by = 'worker' AND ("
    " (gn.executor = 'runner' AND p.route_id IS NOT NULL)"
    " OR (gn.executor = 'hub' AND EXISTS (SELECT 1 FROM hub_turns ht"
    " JOIN flow_submissions fs ON fs.submission_id = ht.submission_id"
    " WHERE fs.chunk_id = p.chunk_id AND fs.node_id = p.node_id"
    " AND ht.started_at >= COALESCE(p.moved_at, p.minted_at)"
    " AND (p.released_at IS NULL OR ht.started_at > p.released_at))))"
    " ORDER BY p.chunk_id LIMIT :batch"
)


def _inspector(ops: Operations) -> sa.Inspector:
    return sa.inspect(ops.get_bind())


def _has_table(ops: Operations) -> bool:
    return _inspector(ops).has_table(_TABLE)


def _indexes(ops: Operations) -> set[str]:
    return {str(i["name"]) for i in _inspector(ops).get_indexes(_TABLE)}


def _create_table(ops: Operations) -> None:
    ops.create_table(
        _TABLE,
        sa.Column("start_id", sa.String(), nullable=False),
        sa.Column("tenant_id", sa.String(), nullable=False),
        sa.Column("chunk_id", sa.String(), nullable=False),
        sa.Column("node_id", sa.String(), nullable=False),
        sa.Column("entered_by", sa.String(), nullable=False),
        sa.Column("user_id", sa.String(), nullable=True),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("ended_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("start_id"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.tenant_id"], name="fk_step_starts_tenant_id"),
        sa.ForeignKeyConstraint(["chunk_id"], ["chunks.chunk_id"], name="fk_step_starts_chunks"),
    )


def _batches(bind: sa.Connection, statement: sa.TextClause) -> Iterator[int]:
    while written := bind.execute(statement, {"batch": _BATCH}).rowcount:
        yield written


def _backfill(bind: sa.Connection) -> Iterator[int]:
    """Backfill a live row per chunk not done, stopped, deleted, or grouped away standing at a worker-judged runner node
    under an unreleased route, or a worker-judged hub node turned at since it arrived and its route was last released;
    none at a gate. It stands where its newest movement, by (recorded_at, epoch, family), put it, else at its entry node;
    entered by that movement, by the live route's claim if later, else by the mint. The INSERT leads its CTEs, so
    SQLite reports the rows written and the batches end."""
    return _batches(bind, _BACKFILL)


def _up(ops: Operations) -> Iterator[str]:
    """Run the upgrade one change at a time, yielding after the table, its index, and each backfill batch."""
    if not _has_table(ops):
        _create_table(ops)
        yield f"create {_TABLE}"
    if _LIVE_INDEX not in _indexes(ops):
        condition = sa.text("ended_at IS NULL")
        ops.create_index(
            _LIVE_INDEX,
            _TABLE,
            ["tenant_id", "chunk_id"],
            unique=True,
            sqlite_where=condition,
            postgresql_where=condition,
        )
        yield f"index {_LIVE_INDEX}"
    for _ in _backfill(ops.get_bind()):
        yield "backfill step starts"


def _down(ops: Operations) -> Iterator[str]:
    """Drop what the upgrade added, one piece at a time, each only while it is there."""
    if _has_table(ops) and _LIVE_INDEX in _indexes(ops):
        ops.drop_index(_LIVE_INDEX, table_name=_TABLE)
        yield f"drop {_LIVE_INDEX}"
    if _has_table(ops):
        ops.drop_table(_TABLE)
        yield f"drop {_TABLE}"


def upgrade() -> None:
    for _ in _up(op):  # pyright: ignore[reportArgumentType]  # alembic's ``op`` proxies an Operations instance.
        pass


def downgrade() -> None:
    for _ in _down(op):  # pyright: ignore[reportArgumentType]  # alembic's ``op`` proxies an Operations instance.
        pass
