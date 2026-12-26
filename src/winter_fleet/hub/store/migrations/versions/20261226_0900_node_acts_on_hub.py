"""Store whether a graph node's agent acts on the hub; every node already minted reads false.

Revision ID: 20261226_0900_node_acts_on_hub
Revises: 20261226_0900_named_leases
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261226_0900_node_acts_on_hub"
down_revision: str | None = "20261226_0900_named_leases"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "graph_nodes"
_COLUMN = "acts_on_hub"


def _existing() -> set[str]:
    return {str(c["name"]) for c in sa.inspect(op.get_bind()).get_columns(_TABLE)}


def upgrade() -> None:
    if _COLUMN not in _existing():
        op.add_column(_TABLE, sa.Column(_COLUMN, sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    if _COLUMN not in _existing():
        return
    copy = f"_alembic_tmp_{_TABLE}"[:50]
    if sa.inspect(op.get_bind()).has_table(copy):
        op.drop_table(copy)
    with op.batch_alter_table(_TABLE) as batch:
        batch.drop_column(_COLUMN)
