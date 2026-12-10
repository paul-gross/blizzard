"""Capture repository history policy with each chunk target."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261210_1000_target_history"
down_revision: str | None = "20261210_0900_repository_history"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "chunk_repository_targets"
_COLUMN = "history"


def _columns(bind: sa.Connection) -> set[str]:
    return {str(column["name"]) for column in sa.inspect(bind).get_columns(_TABLE)}


def upgrade() -> None:
    if _COLUMN not in _columns(op.get_bind()):
        op.add_column(_TABLE, sa.Column(_COLUMN, sa.String(), nullable=False, server_default="any"))


def downgrade() -> None:
    bind = op.get_bind()
    if _COLUMN not in _columns(bind):
        return
    copy = f"_alembic_tmp_{_TABLE}"[:50]
    if sa.inspect(bind).has_table(copy):
        op.drop_table(copy)
    with op.batch_alter_table(_TABLE) as batch:
        batch.drop_column(_COLUMN)
