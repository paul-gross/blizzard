"""Capture each repository's no-CI grace.

Revision ID: 20261213_0900_no_ci_grace
Revises: 20261212_1030
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261213_0900_no_ci_grace"
down_revision: str | None = "20261212_1030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES = ("repositories", "flow_submission_terms")
_COLUMN = "no_ci_grace_seconds"


def _columns(table: str) -> set[str]:
    return {str(c["name"]) for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    for table in _TABLES:
        if _COLUMN not in _columns(table):
            op.add_column(table, sa.Column(_COLUMN, sa.Integer(), nullable=True))


def downgrade() -> None:
    for table in reversed(_TABLES):
        if _COLUMN not in _columns(table):
            continue
        copy = f"_alembic_tmp_{table}"[:50]
        if sa.inspect(op.get_bind()).has_table(copy):
            op.drop_table(copy)
        with op.batch_alter_table(table) as batch:
            batch.drop_column(_COLUMN)
