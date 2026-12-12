"""Require affirmative shell support on registrations and winning routes."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261212_1020"
down_revision: str | None = "20261212_1010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES = ("runner_registrations", "route_created")


def upgrade() -> None:
    for table in _TABLES:
        if "shell_checks" not in {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}:
            op.add_column(table, sa.Column("shell_checks", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    # Column drops can survive a later refusal to remove shell mode.
    node = op.get_bind().scalar(sa.text("SELECT node_id FROM graph_nodes WHERE mode = 'shell' LIMIT 1"))
    if node is not None:
        raise RuntimeError(f"Cannot downgrade: shell node {node} would lose shell admission")
    for table in reversed(_TABLES):
        if "shell_checks" in {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}:
            op.drop_column(table, "shell_checks")
