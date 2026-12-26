"""default graph setting — ``tenant_settings`` gains ``default_graph``, the name of the graph work ingested without one
lands on, defaulting to ``default``. Each tenant that has ever minted a graph named ``default-delivery`` — the name the
packaged triage graph carried before — is set to that name, so it keeps ingesting onto the graph it has, with an
``edit`` change row from the ``migration`` door at the settings' next revision; no stored graph is renamed. The downgrade
drops the column and leaves the settings' revision and change rows, so a revision is never reused.

Revision ID: 20261226_0900_default_graph_setting
Revises: 20261226_0900_named_leases
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence

import sqlalchemy as sa
from alembic import op
from alembic.operations import Operations

from winter_fleet.foundation.store.migrations import migration_clock
from winter_fleet.foundation.store.utc import UtcDateTime

revision: str = "20261226_0900_default_graph_setting"
down_revision: str | None = "20261226_0900_named_leases"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "tenant_settings"
_COLUMN = "default_graph"
_BATCH_COPY = f"_alembic_tmp_{_TABLE}"

_FORMER_NAME = "default-delivery"
_PACKAGED_NAME = "default"
_MIGRATION = "migration"

_graphs = sa.table("graphs", sa.column("tenant_id", sa.String), sa.column("name", sa.String))
_settings = sa.table(
    _TABLE,
    sa.column("tenant_id", sa.String),
    sa.column("revision", sa.Integer),
    sa.column("updated_at", UtcDateTime),
    sa.column("updated_by", sa.String),
    sa.column(_COLUMN, sa.String),
)
_changes = sa.table(
    "config_changes",
    sa.column("recorded_at", UtcDateTime),
    sa.column("actor", sa.String),
    sa.column("door", sa.String),
    sa.column("record_kind", sa.String),
    sa.column("record_key", sa.String),
    sa.column("revision", sa.Integer),
    sa.column("op", sa.String),
    sa.column("diff", sa.Text),
    sa.column("apply_id", sa.String),
    sa.column("tenant_id", sa.String),
    sa.column("project_id", sa.String),
)


def _keep_former_name(bind: sa.Connection) -> None:
    """Point each tenant that ever minted the packaged triage graph under its former name at that name, as an edit of
    its settings: the next revision, and its change row."""
    at = migration_clock().now()
    minted = sa.select(_graphs.c.tenant_id).where(_graphs.c.name == _FORMER_NAME)
    held = bind.execute(
        sa.select(_settings.c.tenant_id, _settings.c.revision)
        .where(_settings.c[_COLUMN] == _PACKAGED_NAME, _settings.c.tenant_id.in_(minted))
        .order_by(_settings.c.tenant_id)
    ).all()
    diff = json.dumps([{"field": _COLUMN, "old": _PACKAGED_NAME, "new": _FORMER_NAME}])
    for tenant_id, revision in held:
        edited = {"revision": revision + 1, "updated_at": at, "updated_by": _MIGRATION, _COLUMN: _FORMER_NAME}
        bind.execute(sa.update(_settings).where(_settings.c.tenant_id == tenant_id).values(edited))
        bind.execute(
            sa.insert(_changes).values(
                recorded_at=at,
                actor=_MIGRATION,
                door=_MIGRATION,
                record_kind=_TABLE,
                record_key=tenant_id,
                revision=revision + 1,
                op="edit",
                diff=diff,
                apply_id=None,
                tenant_id=tenant_id,
                project_id=None,
            )
        )


def _columns(ops: Operations) -> set[str]:
    return {str(c["name"]) for c in sa.inspect(ops.get_bind()).get_columns(_TABLE)}


def _up(ops: Operations) -> Iterator[str]:
    """Add the column with its server default, then keep each tenant on the triage graph's former name where it has a
    graph of it. Both steps are guarded, so a stopped run reruns to the end."""
    if _COLUMN not in _columns(ops):
        ops.add_column(_TABLE, sa.Column(_COLUMN, sa.String(), nullable=False, server_default="default"))
        yield f"add {_TABLE}.{_COLUMN}"
    _keep_former_name(ops.get_bind())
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
