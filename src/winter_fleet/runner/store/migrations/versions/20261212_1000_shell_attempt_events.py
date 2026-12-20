"""Record shell admission, supervisor identity and submission in the runner store."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from winter_fleet.foundation.store.utc import UtcDateTime

revision: str = "20261212_1000_shell_attempt_events"
down_revision: str | None = "20261212_1000_merge_history_usage"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if "shell_attempt_events" in sa.inspect(op.get_bind()).get_table_names():
        op.create_index("ix_shell_attempt_events_lease", "shell_attempt_events", ["lease_id"], if_not_exists=True)
        return
    op.create_table(
        "shell_attempt_events",
        sa.Column("runner_id", sa.String(), nullable=False),
        sa.Column("lease_id", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("at", UtcDateTime(), nullable=False),
        sa.Column("route_id", sa.String()),
        sa.Column("supervisor_pid", sa.Integer()),
        sa.Column("boot_id", sa.String()),
        sa.Column("start_ticks", sa.Integer()),
        sa.PrimaryKeyConstraint("runner_id", "lease_id", "kind"),
        info={"scope": "runner"},
    )
    op.create_index("ix_shell_attempt_events_lease", "shell_attempt_events", ["lease_id"])


def downgrade() -> None:
    if not sa.inspect(op.get_bind()).has_table("shell_attempt_events"):
        return
    active = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT 1 FROM shell_attempt_events e WHERE NOT EXISTS "
                "(SELECT 1 FROM lease_closures c WHERE c.runner_id=e.runner_id AND c.lease_id=e.lease_id) LIMIT 1"
            )
        )
        .first()
    )
    if active is not None:
        raise RuntimeError("Drain active shell leases before downgrading the runner store")
    op.drop_table("shell_attempt_events")
