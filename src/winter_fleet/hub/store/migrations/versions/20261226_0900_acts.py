"""acts — one row per act that changed something, starting empty. Each step inspects the store first, so a stopped run
reruns to the unbroken end.

Revision ID: 20261226_0900_acts
Revises: 20261226_0900_named_leases
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence

import sqlalchemy as sa
from alembic import op
from alembic.operations import Operations

revision: str = "20261226_0900_acts"
down_revision: str | None = "20261226_0900_named_leases"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "acts"
_INDEXES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("ix_acts_tenant_at", ("tenant_id", "at", "act_id")),
    ("ix_acts_tenant_chunk", ("tenant_id", "chunk_id", "at", "act_id")),
    ("ix_acts_tenant_identity", ("tenant_id", "identity_id", "at")),
    ("ix_acts_tenant_via", ("tenant_id", "via", "via_id", "at")),
)


def _has_table(ops: Operations) -> bool:
    return sa.inspect(ops.get_bind()).has_table(_TABLE)


def _indexes(ops: Operations) -> set[str]:
    return {str(i["name"]) for i in sa.inspect(ops.get_bind()).get_indexes(_TABLE)}


def _create_table(ops: Operations) -> None:
    ops.create_table(
        _TABLE,
        sa.Column("act_id", sa.String(), nullable=False),
        sa.Column("tenant_id", sa.String(), nullable=False),
        sa.Column("at", sa.DateTime(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("verb", sa.String(), nullable=True),
        sa.Column("project_id", sa.String(), nullable=True),
        sa.Column("subject_kind", sa.String(), nullable=False),
        sa.Column("subject_id", sa.String(), nullable=False),
        sa.Column("subject_name", sa.String(), nullable=False),
        sa.Column("chunk_id", sa.String(), nullable=True),
        sa.Column("user_id", sa.String(), nullable=True),
        sa.Column("identity_id", sa.String(), nullable=True),
        sa.Column("identity_name", sa.String(), nullable=True),
        sa.Column("via", sa.String(), nullable=False),
        sa.Column("via_id", sa.String(), nullable=True),
        sa.Column("via_name", sa.String(), nullable=True),
        sa.PrimaryKeyConstraint("act_id"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.tenant_id"], name="fk_acts_tenant_id"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.project_id"], name="fk_acts_projects"),
        sa.ForeignKeyConstraint(["chunk_id"], ["chunks.chunk_id"], name="fk_acts_chunks"),
    )


def _up(ops: Operations) -> Iterator[str]:
    """Run the upgrade one change at a time, yielding after the table and each of its indexes."""
    if not _has_table(ops):
        _create_table(ops)
        yield f"create {_TABLE}"
    for name, columns in _INDEXES:
        if name not in _indexes(ops):
            ops.create_index(name, _TABLE, list(columns))
            yield f"index {name}"


def _down(ops: Operations) -> Iterator[str]:
    """Drop what the upgrade added, one piece at a time, each only while it is there."""
    if not _has_table(ops):
        return
    for name, _ in reversed(_INDEXES):
        if name in _indexes(ops):
            ops.drop_index(name, table_name=_TABLE)
            yield f"drop {name}"
    ops.drop_table(_TABLE)
    yield f"drop {_TABLE}"


def upgrade() -> None:
    for _ in _up(op):  # pyright: ignore[reportArgumentType]  # alembic's ``op`` proxies an Operations instance.
        pass


def downgrade() -> None:
    for _ in _down(op):  # pyright: ignore[reportArgumentType]  # alembic's ``op`` proxies an Operations instance.
        pass
