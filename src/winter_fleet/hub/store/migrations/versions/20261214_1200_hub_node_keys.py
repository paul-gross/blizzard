"""Store a hub node's own ``stuck_after``, park poll floor, and action timeout.

Revision ID: 20261214_1200_hub_node_keys
Revises: 20261214_1100_node_ci_reruns
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261214_1200_hub_node_keys"
down_revision: str | None = "20261214_1100_node_ci_reruns"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "graph_nodes"
_COLUMNS = ("stuck_after", "park_poll_floor_seconds", "action_timeout_seconds")


def _existing() -> set[str]:
    return {str(c["name"]) for c in sa.inspect(op.get_bind()).get_columns(_TABLE)}


def upgrade() -> None:
    existing = _existing()
    for name in _COLUMNS:
        if name not in existing:
            op.add_column(_TABLE, sa.Column(name, sa.Integer(), nullable=True))


def downgrade() -> None:
    existing = _existing()
    names = [name for name in reversed(_COLUMNS) if name in existing]
    if not names:
        return
    copy = f"_alembic_tmp_{_TABLE}"[:50]
    if sa.inspect(op.get_bind()).has_table(copy):
        op.drop_table(copy)
    with op.batch_alter_table(_TABLE) as batch:
        for name in names:
            batch.drop_column(name)
