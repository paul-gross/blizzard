"""Add environments_wanted to chunks, defaulting existing and old-writer rows to one."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261206_0900_chunk_demand"
down_revision: str | None = "20261207_0900_transition_finish_order_indexes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if "environments_wanted" not in {c["name"] for c in sa.inspect(op.get_bind()).get_columns("chunks")}:
        op.add_column("chunks", sa.Column("environments_wanted", sa.Integer(), nullable=False, server_default="1"))


def downgrade() -> None:
    bind = op.get_bind()
    if "environments_wanted" not in {c["name"] for c in sa.inspect(bind).get_columns("chunks")}:
        return
    with op.batch_alter_table("chunks") as batch:
        batch.drop_column("environments_wanted")
