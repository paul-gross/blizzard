"""Create durable lease-less route-release intents."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from winter_fleet.foundation.store.utc import UtcDateTime

revision: str = "20261207_1000_binding_release"
down_revision: str | None = "20261206_1000_binding_recovery"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    tables = sa.inspect(op.get_bind()).get_table_names()
    if "binding_release_intents" not in tables:
        _create_intents()
    if "binding_release_completions" not in tables:
        _create_completions()


def _create_intents() -> None:
    op.create_table(
        "binding_release_intents",
        sa.Column("runner_id", sa.String(), nullable=False),
        sa.Column("chunk_id", sa.String(), nullable=False),
        sa.Column("attempt_id", sa.String(), nullable=False),
        sa.Column("route_id", sa.String(), nullable=False),
        sa.Column("epoch", sa.Integer(), nullable=False),
        sa.Column("workspace_id", sa.String(), nullable=False),
        sa.Column("environment_ids", sa.Text(), nullable=False),
        sa.Column("binding_ids", sa.Text(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("recorded_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("runner_id", "chunk_id", "attempt_id"),
        info={"scope": "runner"},
    )


def _create_completions() -> None:
    op.create_table(
        "binding_release_completions",
        sa.Column("runner_id", sa.String(), nullable=False),
        sa.Column("chunk_id", sa.String(), nullable=False),
        sa.Column("attempt_id", sa.String(), nullable=False),
        sa.Column("route_id", sa.String(), nullable=False),
        sa.Column("epoch", sa.Integer(), nullable=False),
        sa.Column("completed_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("runner_id", "chunk_id", "attempt_id"),
        info={"scope": "runner"},
    )


def downgrade() -> None:
    op.drop_table("binding_release_completions")
    op.drop_table("binding_release_intents")
