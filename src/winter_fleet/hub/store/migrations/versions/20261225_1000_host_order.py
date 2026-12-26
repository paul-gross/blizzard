"""Host display order. NULL preserves the original added_at, host_id ordering without a backfill."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261225_1000_host_order"
down_revision: str | None = "20261225_1000_end_marks"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _has_position() -> bool:
    return any(c["name"] == "display_position" for c in sa.inspect(op.get_bind()).get_columns("hosts"))


def upgrade() -> None:
    if not _has_position():
        op.add_column("hosts", sa.Column("display_position", sa.Integer(), nullable=True))


def downgrade() -> None:
    if _has_position():
        op.drop_column("hosts", "display_position")
