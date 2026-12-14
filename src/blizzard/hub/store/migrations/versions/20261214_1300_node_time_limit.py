"""Record each graph node's authored wall-clock bound on one attempt.

Revision ID: 20261214_1300_node_time_limit
Revises: 20261214_1200_hub_node_keys
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261214_1300_node_time_limit"
down_revision: str | None = "20261214_1200_hub_node_keys"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "graph_nodes"
_COLUMN = "time_limit_seconds"


def _exists() -> bool:
    return _COLUMN in {str(c["name"]) for c in sa.inspect(op.get_bind()).get_columns(_TABLE)}


def upgrade() -> None:
    if not _exists():
        op.add_column(_TABLE, sa.Column(_COLUMN, sa.Integer(), nullable=True))


def downgrade() -> None:
    if not _exists():
        return
    copy = f"_alembic_tmp_{_TABLE}"[:50]
    if sa.inspect(op.get_bind()).has_table(copy):
        op.drop_table(copy)
    with op.batch_alter_table(_TABLE) as batch:
        batch.drop_column(_COLUMN)
