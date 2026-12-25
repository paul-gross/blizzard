"""default graph setting — ``tenant_settings`` gains ``default_graph``, the name of the graph work ingested without one
lands on, defaulting to ``default``. Each tenant that has ever minted a graph named ``default-delivery`` — the name the
packaged triage graph carried before — is set to that name, so it keeps ingesting onto the graph it has; no stored graph
is renamed.

Revision ID: 20261226_0900_default_graph_setting
Revises: 20261225_0900_step_starts
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence

import sqlalchemy as sa
from alembic import op
from alembic.operations import Operations

revision: str = "20261226_0900_default_graph_setting"
down_revision: str | None = "20261225_0900_step_starts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "tenant_settings"
_COLUMN = "default_graph"
_BATCH_COPY = f"_alembic_tmp_{_TABLE}"

#: Points each tenant that ever minted the packaged triage graph under its former name at that name.
_KEEP_FORMER_NAME = sa.text(
    "UPDATE tenant_settings SET default_graph = 'default-delivery'"
    " WHERE default_graph = 'default' AND EXISTS (SELECT 1 FROM graphs g"
    " WHERE g.tenant_id = tenant_settings.tenant_id AND g.name = 'default-delivery')"
)


def _columns(ops: Operations) -> set[str]:
    return {str(c["name"]) for c in sa.inspect(ops.get_bind()).get_columns(_TABLE)}


def _up(ops: Operations) -> Iterator[str]:
    """Add the column with its server default, then keep each tenant on the triage graph's former name where it has a
    graph of it. Both steps are guarded, so a stopped run reruns to the end."""
    if _COLUMN not in _columns(ops):
        ops.add_column(_TABLE, sa.Column(_COLUMN, sa.String(), nullable=False, server_default="default"))
        yield f"add {_TABLE}.{_COLUMN}"
    ops.get_bind().execute(_KEEP_FORMER_NAME)
    yield "keep default-delivery where minted"


def _down(ops: Operations) -> Iterator[str]:
    """Drop the column while it is there, removing a stale SQLite batch copy first."""
    if sa.inspect(ops.get_bind()).has_table(_BATCH_COPY):
        ops.drop_table(_BATCH_COPY)
        yield f"drop {_BATCH_COPY}"
    if _COLUMN in _columns(ops):
        with ops.batch_alter_table(_TABLE) as batch:
            batch.drop_column(_COLUMN)
        yield f"drop {_TABLE}.{_COLUMN}"


def upgrade() -> None:
    for _ in _up(op):  # pyright: ignore[reportArgumentType]  # alembic's ``op`` proxies an Operations instance.
        pass


def downgrade() -> None:
    for _ in _down(op):  # pyright: ignore[reportArgumentType]  # alembic's ``op`` proxies an Operations instance.
        pass
