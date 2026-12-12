"""Retain the history requirement captured for each prepared target."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261210_1000_binding_history"
down_revision: str | None = "20261207_1000_binding_release"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("binding_targets")}
    if "history" not in columns:
        op.add_column("binding_targets", sa.Column("history", sa.String(), nullable=False, server_default="any"))


def downgrade() -> None:
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("binding_targets")}
    if "history" in columns:
        op.drop_column("binding_targets", "history")
