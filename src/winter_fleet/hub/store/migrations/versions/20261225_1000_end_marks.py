"""Freeze each end's optional mark on the graph mint, indexed for the sparse marks read.

Revision ID: 20261225_1000_end_marks
Revises: 20261225_0900_step_starts
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261225_1000_end_marks"
down_revision: str | None = "20261225_0900_step_starts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = ("done_emoji", "done_icon_digest", "stopped_emoji", "stopped_icon_digest")


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    columns = {column["name"] for column in inspector.get_columns("graphs")}
    indexes = {index["name"] for index in inspector.get_indexes("graphs")}
    for column in _COLUMNS:
        if column not in columns:
            op.add_column("graphs", sa.Column(column, sa.String(), nullable=True))
        name = f"ix_graphs_tenant_{column}"
        if name not in indexes:
            op.create_index(name, "graphs", ["tenant_id", column])


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    indexes = {index["name"] for index in inspector.get_indexes("graphs")}
    for column in _COLUMNS:
        name = f"ix_graphs_tenant_{column}"
        if name in indexes:
            op.drop_index(name, table_name="graphs")
    if inspector.has_table("_alembic_tmp_graphs"):
        op.drop_table("_alembic_tmp_graphs")
    columns = {column["name"] for column in inspector.get_columns("graphs")}
    with op.batch_alter_table("graphs") as batch:
        for column in _COLUMNS:
            if column in columns:
                batch.drop_column(column)
