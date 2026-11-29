"""Add the optional account fingerprint stored with each external-usage sample."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261129_0900_subscription_fingerprint"
down_revision: str | None = "20261117_0900_transition_reason"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES = ("host_external_usage", "runner_external_usage")


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for table in _TABLES:
        if "fingerprint" not in {c["name"] for c in inspector.get_columns(table)}:
            op.add_column(table, sa.Column("fingerprint", sa.String(), nullable=True))


def downgrade() -> None:
    for table in _TABLES:
        with op.batch_alter_table(table) as batch:
            batch.drop_column("fingerprint")
