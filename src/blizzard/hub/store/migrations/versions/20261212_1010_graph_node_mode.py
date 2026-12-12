"""Persist shell mode separately from legacy inline runner commands."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261212_1010"
down_revision: str | None = "20261212_1000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _has_mode() -> bool:
    return "mode" in {c["name"] for c in sa.inspect(op.get_bind()).get_columns("graph_nodes")}


def upgrade() -> None:
    if not _has_mode():
        op.add_column("graph_nodes", sa.Column("mode", sa.String(), nullable=True))


def downgrade() -> None:
    if not _has_mode():
        return
    node = op.get_bind().scalar(sa.text("SELECT node_id FROM graph_nodes WHERE mode = 'shell' LIMIT 1"))
    if node is not None:
        raise RuntimeError(f"Cannot downgrade: shell node {node} would be interpreted as inline commands")
    with op.batch_alter_table("graph_nodes") as batch:
        batch.drop_column("mode")
