"""Hold each work source's reads, and bound its requests, by its own settings.

Revision ID: 20261213_1200_work_source_reads
Revises: 20261213_1000
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "20261213_1200_work_source_reads"
down_revision: str | None = "20261213_1000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "work_sources"
_COLUMNS: tuple[tuple[str, Callable[[], sa.types.TypeEngine[Any]]], ...] = (
    ("held_for_seconds", sa.Integer),
    ("timeout_seconds", sa.Float),
)


def _columns() -> set[str]:
    return {str(c["name"]) for c in sa.inspect(op.get_bind()).get_columns(_TABLE)}


def upgrade() -> None:
    present = _columns()
    for name, kind in _COLUMNS:
        if name not in present:
            op.add_column(_TABLE, sa.Column(name, kind(), nullable=True))


def downgrade() -> None:
    present = _columns()
    dropped = [name for name, _ in _COLUMNS if name in present]
    if not dropped:
        return
    copy = f"_alembic_tmp_{_TABLE}"[:50]
    if sa.inspect(op.get_bind()).has_table(copy):
        op.drop_table(copy)
    with op.batch_alter_table(_TABLE) as batch:
        for name in dropped:
            batch.drop_column(name)
