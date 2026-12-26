"""Add the host's record of each signed-in person's last confirmation and refusal by the hub."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from winter_fleet.foundation.store.utc import UtcDateTime

revision: str = "20261225_1000_sign_in_checks"
down_revision: str | None = "20261219_1000_shell_start_ticks_bigint"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if not sa.inspect(op.get_bind()).has_table("sign_in_checks"):
        op.create_table(
            "sign_in_checks",
            sa.Column("user_id", sa.String(), primary_key=True),
            sa.Column("confirmed_at", UtcDateTime(), nullable=True),
            sa.Column("role", sa.String(), nullable=True),
            sa.Column("verbs", sa.Text(), nullable=True),
            sa.Column("refused_at", UtcDateTime(), nullable=True),
        )


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("sign_in_checks"):
        op.drop_table("sign_in_checks")
