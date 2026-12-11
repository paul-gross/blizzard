"""Add a nullable ``usage_facts.effort``: the effort each invocation was launched at. Existing rows stay ``NULL``,
which reads as unknown."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261210_0900_usage_effort"
down_revision: str | None = "20261206_0900_chunk_demand"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _has_effort(bind: sa.Connection) -> bool:
    return "effort" in {c["name"] for c in sa.inspect(bind).get_columns("usage_facts")}


def upgrade() -> None:
    if not _has_effort(op.get_bind()):
        op.add_column("usage_facts", sa.Column("effort", sa.String(), nullable=True))


def downgrade() -> None:
    if not _has_effort(op.get_bind()):
        return
    with op.batch_alter_table("usage_facts") as batch:
        batch.drop_column("effort")
