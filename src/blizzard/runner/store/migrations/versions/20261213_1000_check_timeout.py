"""Freeze the per-check bound at lease mint."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261213_1000_check_timeout"
down_revision: str | None = "20261212_1200_store_locks"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    columns = sa.inspect(op.get_bind()).get_columns("lease_context")
    if not any(column["name"] == "checks_timeout_seconds" for column in columns):
        op.add_column("lease_context", sa.Column("checks_timeout_seconds", sa.Integer(), nullable=True))


def downgrade() -> None:
    columns = sa.inspect(op.get_bind()).get_columns("lease_context")
    if not any(column["name"] == "checks_timeout_seconds" for column in columns):
        return
    copy = "_alembic_tmp_lease_context"[:50]
    if sa.inspect(op.get_bind()).has_table(copy):
        op.drop_table(copy)
    with op.batch_alter_table("lease_context") as batch:
        batch.drop_column("checks_timeout_seconds")
