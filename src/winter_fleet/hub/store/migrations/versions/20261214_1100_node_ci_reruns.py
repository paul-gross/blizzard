"""Store how many times a hub node's landing reruns a failed inherited check on one head.

Revision ID: 20261214_1100_node_ci_reruns
Revises: 20261213_1300_forge_call_timing
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261214_1100_node_ci_reruns"
down_revision: str | None = "20261213_1300_forge_call_timing"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "graph_nodes"
_COLUMN = "ci_reruns"


def _existing() -> set[str]:
    return {str(c["name"]) for c in sa.inspect(op.get_bind()).get_columns(_TABLE)}


def upgrade() -> None:
    if _COLUMN not in _existing():
        op.add_column(_TABLE, sa.Column(_COLUMN, sa.Integer(), nullable=True))


def downgrade() -> None:
    if _COLUMN not in _existing():
        return
    copy = f"_alembic_tmp_{_TABLE}"[:50]
    if sa.inspect(op.get_bind()).has_table(copy):
        op.drop_table(copy)
    with op.batch_alter_table(_TABLE) as batch:
        batch.drop_column(_COLUMN)
