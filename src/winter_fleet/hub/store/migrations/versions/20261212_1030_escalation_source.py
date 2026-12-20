"""Keep the originating completion on hub-authored escalation facts."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261212_1030"
down_revision: str | None = "20261212_1020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = ("source_node_id", "choice")


def upgrade() -> None:
    existing = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("escalations")}
    for name in _COLUMNS:
        if name not in existing:
            op.add_column("escalations", sa.Column(name, sa.String(), nullable=True))


def downgrade() -> None:
    existing = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("escalations")}
    for name in reversed(_COLUMNS):
        if name in existing:
            op.drop_column("escalations", name)
