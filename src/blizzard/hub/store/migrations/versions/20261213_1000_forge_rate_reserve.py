"""Let a forge record set the share of its rate limit held back from watching and sweeping callers."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261213_1000"
down_revision: str | None = "20261213_0900_no_ci_grace"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = ("rate_reserve_watching_pct", "rate_reserve_sweeping_pct")


def upgrade() -> None:
    existing = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("forges")}
    for name in _COLUMNS:
        if name not in existing:
            op.add_column("forges", sa.Column(name, sa.Integer(), nullable=True))


def downgrade() -> None:
    existing = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("forges")}
    for name in reversed(_COLUMNS):
        if name in existing:
            op.drop_column("forges", name)
