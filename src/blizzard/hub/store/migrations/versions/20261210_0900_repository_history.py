"""Add the repository history requirement."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261210_0900_repository_history"
down_revision: str | tuple[str, ...] | None = (
    "20261206_0900_chunk_demand",
    "20261207_0900_transition_finish_order_indexes",
)
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("repositories", sa.Column("history", sa.String(), nullable=False, server_default="any"))


def downgrade() -> None:
    op.drop_column("repositories", "history")
