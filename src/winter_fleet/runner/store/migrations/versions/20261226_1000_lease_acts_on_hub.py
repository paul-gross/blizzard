"""Record on each lease whether its step acts on the hub; every lease already minted reads false."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261226_1000_lease_acts_on_hub"
down_revision: str | None = "20261225_1000_sign_in_checks"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "leases"
_COLUMN = "acts_on_hub"


def _present() -> bool:
    return any(column["name"] == _COLUMN for column in sa.inspect(op.get_bind()).get_columns(_TABLE))


def upgrade() -> None:
    if not _present():
        op.add_column(_TABLE, sa.Column(_COLUMN, sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    if not _present():
        return
    copy = f"_alembic_tmp_{_TABLE}"[:50]
    if sa.inspect(op.get_bind()).has_table(copy):
        op.drop_table(copy)
    with op.batch_alter_table(_TABLE) as batch:
        batch.drop_column(_COLUMN)
