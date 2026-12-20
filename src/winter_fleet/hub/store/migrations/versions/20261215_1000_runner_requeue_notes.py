"""runner requeue notes — a person's note a runner reports with its own requeue of a needs_human chunk.

Creates `runner_requeue_notes`, indexed per tenant and chunk, no backfill; a rerun skips it.
Revision ID: 20261215_1000_runner_requeue_notes
Revises: 20261215_1000_event_log_keyset_indexes
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from winter_fleet.foundation.store.utc import UtcDateTime

revision: str = "20261215_1000_runner_requeue_notes"
down_revision: str | None = "20261215_1000_event_log_keyset_indexes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "runner_requeue_notes"


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(_TABLE):
        return
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("chunk_id", sa.String(), nullable=False),
        sa.Column("runner_id", sa.String(), nullable=False),
        sa.Column("requeued_at", UtcDateTime(), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("recorded_at", UtcDateTime(), nullable=False),
        sa.Column("tenant_id", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(["chunk_id"], ["chunks.chunk_id"]),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.tenant_id"], name=f"fk_{_TABLE}_tenant_id"),
    )
    op.create_index(f"ix_{_TABLE}_tenant_chunk_id", _TABLE, ["tenant_id", "chunk_id"])


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(_TABLE):
        op.drop_index(f"ix_{_TABLE}_tenant_chunk_id", table_name=_TABLE)
        op.drop_table(_TABLE)
