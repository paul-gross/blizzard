"""Index ``event_log`` for a keyset-paged read, and per kind.

``(tenant_id, recorded_at, id)`` replaces ``(tenant_id, recorded_at)``, its prefix, so a page seeks its position.
``(tenant_id, kind, recorded_at, id)`` keeps a filter on a rare kind seeking rather than walking the tenant's history.

Revision ID: 20261215_1000_event_log_keyset_indexes
Revises: 20261214_1400_node_nudges
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261215_1000_event_log_keyset_indexes"
down_revision: str | None = "20261214_1400_node_nudges"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "event_log"
_REPLACED = ("ix_event_log_tenant_recorded_at", ["tenant_id", "recorded_at"])
_ADDED = (
    ("ix_event_log_tenant_recorded_at_id", ["tenant_id", "recorded_at", "id"]),
    ("ix_event_log_tenant_kind_recorded_at_id", ["tenant_id", "kind", "recorded_at", "id"]),
)


def _existing() -> set[str | None]:
    return {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(_TABLE)}


def upgrade() -> None:
    existing = _existing()
    for name, columns in _ADDED:
        if name not in existing:
            op.create_index(name, _TABLE, columns, unique=False)
    name, _ = _REPLACED
    if name in existing:
        op.drop_index(name, table_name=_TABLE)


def downgrade() -> None:
    existing = _existing()
    name, columns = _REPLACED
    if name not in existing:
        op.create_index(name, _TABLE, columns, unique=False)
    for name, _ in _ADDED:
        if name in existing:
            op.drop_index(name, table_name=_TABLE)
