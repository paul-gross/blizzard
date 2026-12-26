"""Keep the last lease version for each tenant and name."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261226_0900_named_leases"
down_revision: str | None = "20261225_1000_host_order"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if not sa.inspect(op.get_bind()).has_table("named_leases"):
        op.create_table(
            "named_leases",
            sa.Column("tenant_id", sa.String(), nullable=False),
            sa.Column("name", sa.String(), nullable=False),
            sa.Column("holder", sa.String(), nullable=True),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.Column("expires_at", sa.DateTime(), nullable=True),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.tenant_id"], name="fk_named_leases_tenant_id"),
            sa.PrimaryKeyConstraint("tenant_id", "name", name="pk_named_leases"),
        )


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("named_leases"):
        op.drop_table("named_leases")
