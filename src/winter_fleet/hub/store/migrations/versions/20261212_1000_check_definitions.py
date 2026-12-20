"""Store independent named checks on repositories, project links and projects."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261212_1000"
down_revision: str | None = "20261212_0900_merge_history_credentials"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OWNERS = ("repositories", "project_repository_links", "projects")


def _columns(owner: str) -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(owner)}


def upgrade() -> None:
    op.create_index(
        "ix_project_repository_links_tenant_project",
        "project_repository_links",
        ["tenant_id", "project_id"],
        if_not_exists=True,
    )
    for owner in _OWNERS:
        columns = _columns(owner)
        if "check_definitions" not in columns:
            op.add_column(owner, sa.Column("check_definitions", sa.Text(), nullable=False, server_default="[]"))
        if "checks_revision" not in columns:
            op.add_column(owner, sa.Column("checks_revision", sa.Integer(), nullable=False, server_default="0"))


def downgrade() -> None:
    bind = op.get_bind()
    for owner in _OWNERS:
        if "check_definitions" in _columns(owner):
            table = sa.table(owner, sa.column("check_definitions"))
            if bind.scalar(sa.select(sa.exists().where(table.c.check_definitions != "[]"))):
                raise RuntimeError(f"Remove all checks from {owner} before downgrading")
    op.drop_index("ix_project_repository_links_tenant_project", table_name="project_repository_links", if_exists=True)
    for owner in _OWNERS:
        columns = _columns(owner)
        for column in ("checks_revision", "check_definitions"):
            if column in columns:
                op.drop_column(owner, column)
