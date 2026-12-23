"""Marks: an emoji or an icon on a graph, a graph node, a host and a runner, and the icons they name.

Creates ``mark_icons``, keyed by tenant and digest, and adds ``emoji`` and ``icon_digest`` to the four tables, null on
every existing row. Graphs and nodes are read by their mark, so each of their columns has a tenant-led index.

Revision ID: 20261224_0900_marks
Revises: 20261223_0900_actors_by_id
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261224_0900_marks"
down_revision: str | None = "20261223_0900_actors_by_id"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ICONS = "mark_icons"
_COLUMNS = ("emoji", "icon_digest")
_INDEXED = ("graphs", "graph_nodes")
_MARKED = (*_INDEXED, "hosts", "runner_registrations")


def _columns(table: str) -> set[str]:
    return {str(column["name"]) for column in sa.inspect(op.get_bind()).get_columns(table)}


def _indexes(table: str) -> set[str | None]:
    return {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(table)}


def upgrade() -> None:
    if not sa.inspect(op.get_bind()).has_table(_ICONS):
        op.create_table(
            _ICONS,
            sa.Column("digest", sa.String(), nullable=False),
            sa.Column("media_type", sa.String(), nullable=False),
            sa.Column("data", sa.LargeBinary(), nullable=False),
            sa.Column("tenant_id", sa.String(), nullable=False),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.tenant_id"], name="fk_mark_icons_tenant_id"),
            sa.PrimaryKeyConstraint("tenant_id", "digest", name="pk_mark_icons"),
        )
    for table in _MARKED:
        existing = _columns(table)
        for column in _COLUMNS:
            if column not in existing:
                op.add_column(table, sa.Column(column, sa.String(), nullable=True))
    for table in _INDEXED:
        existing_indexes = _indexes(table)
        for column in _COLUMNS:
            name = f"ix_{table}_tenant_{column}"
            if name not in existing_indexes:
                op.create_index(name, table, ["tenant_id", column])


def downgrade() -> None:
    for table in _INDEXED:
        existing_indexes = _indexes(table)
        for column in _COLUMNS:
            name = f"ix_{table}_tenant_{column}"
            if name in existing_indexes:
                op.drop_index(name, table_name=table)
    for table in reversed(_MARKED):
        held = _columns(table).intersection(_COLUMNS)
        if not held:
            continue
        copy = f"_alembic_tmp_{table}"[:50]
        if sa.inspect(op.get_bind()).has_table(copy):
            op.drop_table(copy)
        with op.batch_alter_table(table) as batch:
            for column in _COLUMNS:
                if column in held:
                    batch.drop_column(column)
    if sa.inspect(op.get_bind()).has_table(_ICONS):
        op.drop_table(_ICONS)
