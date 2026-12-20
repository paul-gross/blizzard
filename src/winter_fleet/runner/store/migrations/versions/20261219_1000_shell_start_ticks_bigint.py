"""Widen a shell supervisor's start ticks, which outgrow 32 bits after about 249 days of host uptime."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from winter_fleet.foundation.store.migrations import MigrationRefused

revision: str = "20261219_1000_shell_start_ticks_bigint"
down_revision: str | None = "20261214_1100_produces_nudges"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "shell_attempt_events"
_INT32_MAX = 2**31 - 1


def _is_wide() -> bool:
    columns = {column["name"]: column["type"] for column in sa.inspect(op.get_bind()).get_columns(_TABLE)}
    return isinstance(columns["start_ticks"], sa.BigInteger)


def _drop_stale_copy() -> None:
    copy = f"_alembic_tmp_{_TABLE}"[:50]
    if sa.inspect(op.get_bind()).has_table(copy):
        op.drop_table(copy)


def upgrade() -> None:
    wide = _is_wide()  # reads the table first: a copy is stale only while the original stands
    _drop_stale_copy()
    if wide:
        return
    with op.batch_alter_table(_TABLE) as batch:
        batch.alter_column("start_ticks", existing_type=sa.Integer(), type_=sa.BigInteger())


def downgrade() -> None:
    wide = _is_wide()
    _drop_stale_copy()
    if not wide:
        return
    events = sa.table(_TABLE, sa.column("start_ticks", sa.BigInteger()))
    too_wide = sa.select(events.c.start_ticks).where(events.c.start_ticks > _INT32_MAX).limit(1)
    if op.get_bind().execute(too_wide).first() is not None:
        raise MigrationRefused(
            "shell_attempt_events holds a start_ticks past 32 bits, recorded on a host up for more than about 249 days, "
            "and the older schema cannot hold it; restore the store's backup from before the upgrade instead"
        )
    with op.batch_alter_table(_TABLE) as batch:
        batch.alter_column("start_ticks", existing_type=sa.BigInteger(), type_=sa.Integer())
