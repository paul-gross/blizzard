"""Capture each forge's call attempt timeout and the waits before re-attempting it when unavailable.

Revision ID: 20261213_1300_forge_call_timing
Revises: 20261213_1200_work_source_reads
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261213_1300_forge_call_timing"
down_revision: str | None = "20261213_1200_work_source_reads"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "forges"
_COLUMNS = ("attempt_timeout_seconds", "retry_delays_seconds")


def _existing() -> set[str]:
    return {str(c["name"]) for c in sa.inspect(op.get_bind()).get_columns(_TABLE)}


def upgrade() -> None:
    existing = _existing()
    if "attempt_timeout_seconds" not in existing:
        op.add_column(_TABLE, sa.Column("attempt_timeout_seconds", sa.Float(), nullable=True))
    if "retry_delays_seconds" not in existing:
        op.add_column(_TABLE, sa.Column("retry_delays_seconds", sa.Text(), nullable=True))


def downgrade() -> None:
    existing = _existing()
    names = [name for name in reversed(_COLUMNS) if name in existing]
    if not names:
        return
    copy = f"_alembic_tmp_{_TABLE}"[:50]
    if sa.inspect(op.get_bind()).has_table(copy):
        op.drop_table(copy)
    with op.batch_alter_table(_TABLE) as batch:
        for name in names:
            batch.drop_column(name)
