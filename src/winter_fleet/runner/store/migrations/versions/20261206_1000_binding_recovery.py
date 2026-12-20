"""Create the runner-scoped binding-recovery journal.

Revision ID: 20261206_1000_binding_recovery
Revises: 20261124_1000_transcript_payload_bytes
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from winter_fleet.foundation.store.utc import UtcDateTime

revision: str = "20261206_1000_binding_recovery"
down_revision: str | None = "20261124_1000_transcript_payload_bytes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    tables = sa.inspect(op.get_bind()).get_table_names()
    if "binding_recoveries" not in tables:
        _create_intents()
    if "binding_recovery_completions" not in tables:
        _create_completions()


def _create_intents() -> None:
    op.create_table(
        "binding_recoveries",
        sa.Column("runner_id", sa.String(), nullable=False),
        sa.Column("chunk_id", sa.String(), nullable=False),
        sa.Column("attempt_id", sa.String(), nullable=False),
        sa.Column("lease_id", sa.String(), nullable=False),
        sa.Column("route_id", sa.String(), nullable=False),
        sa.Column("epoch", sa.Integer(), nullable=False),
        sa.Column("workspace_id", sa.String(), nullable=False),
        sa.Column("environment_ids", sa.Text(), nullable=False),
        sa.Column("binding_ids", sa.Text(), nullable=False),
        sa.Column("recorded_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("runner_id", "chunk_id", "attempt_id"),
        info={"scope": "runner"},
    )


def _create_completions() -> None:
    op.create_table(
        "binding_recovery_completions",
        sa.Column("runner_id", sa.String(), nullable=False),
        sa.Column("chunk_id", sa.String(), nullable=False),
        sa.Column("attempt_id", sa.String(), nullable=False),
        sa.Column("lease_id", sa.String(), nullable=False),
        sa.Column("route_id", sa.String(), nullable=False),
        sa.Column("completed_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("runner_id", "chunk_id", "attempt_id"),
        info={"scope": "runner"},
    )


def downgrade() -> None:
    op.drop_table("binding_recovery_completions")
    op.drop_table("binding_recoveries")
