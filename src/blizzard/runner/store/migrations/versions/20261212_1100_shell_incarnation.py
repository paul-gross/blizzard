"""Fence cleanup receipts by supervisor incarnation. Older running rows lack proof."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261212_1100_shell_incarnation"
down_revision: str | None = "20261212_1000_shell_attempt_events"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    columns = sa.inspect(op.get_bind()).get_columns("shell_attempt_events")
    if not any(column["name"] == "incarnation" for column in columns):
        op.add_column("shell_attempt_events", sa.Column("incarnation", sa.String()))


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("shell_attempt_events"):
        return
    if not any(column["name"] == "incarnation" for column in inspector.get_columns("shell_attempt_events")):
        return
    active = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT 1 FROM shell_attempt_events e WHERE e.kind = 'running' AND NOT EXISTS "
                "(SELECT 1 FROM lease_closures c WHERE c.runner_id=e.runner_id AND c.lease_id=e.lease_id) LIMIT 1"
            )
        )
        .first()
    )
    if active is not None:
        raise RuntimeError("Drain active shell supervisors before dropping cleanup identities")
    copy = "_alembic_tmp_shell_attempt_events"[:50]
    if sa.inspect(op.get_bind()).has_table(copy):
        op.drop_table(copy)
    with op.batch_alter_table("shell_attempt_events") as batch:
        batch.drop_column("incarnation")
