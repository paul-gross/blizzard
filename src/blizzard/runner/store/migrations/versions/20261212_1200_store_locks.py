"""Add host-local lock rows, created on first acquisition."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261212_1200_store_locks"
down_revision: str | None = "20261212_1100_shell_incarnation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if not sa.inspect(op.get_bind()).has_table("store_locks"):
        op.create_table(
            "store_locks",
            sa.Column("namespace", sa.String(), primary_key=True),
            sa.Column("key", sa.String(), primary_key=True),
        )


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("store_locks"):
        op.drop_table("store_locks")
