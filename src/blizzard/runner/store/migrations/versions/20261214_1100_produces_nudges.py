"""Freeze the nudge budget at lease mint and key each nudge fact on the exit it spent."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261214_1100_produces_nudges"
down_revision: str | None = "20261214_1000_lease_time_limit"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = (("lease_context", "nudges"), ("nudge_facts", "exit_generation"))


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for table, column in _COLUMNS:
        if not any(existing["name"] == column for existing in inspector.get_columns(table)):
            op.add_column(table, sa.Column(column, sa.Integer(), nullable=True))


def downgrade() -> None:
    for table, column in _COLUMNS:
        if not any(existing["name"] == column for existing in sa.inspect(op.get_bind()).get_columns(table)):
            continue
        copy = f"_alembic_tmp_{table}"[:50]
        if sa.inspect(op.get_bind()).has_table(copy):
            op.drop_table(copy)
        with op.batch_alter_table(table) as batch:
            batch.drop_column(column)
