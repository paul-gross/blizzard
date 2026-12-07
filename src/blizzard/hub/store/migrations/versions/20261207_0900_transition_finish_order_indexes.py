"""Index ``transitions`` in finish order, and per chunk by the node reached.

``(tenant_id, to_node_id, recorded_at)`` replaces ``(tenant_id, to_node_id)``, its prefix.
``(tenant_id, chunk_id, to_node_id, recorded_at)`` keeps a per-chunk probe on its chunk beside it."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261207_0900_transition_finish_order_indexes"
down_revision: str | None = "20261129_0900_subscription_fingerprint"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "transitions"
_REPLACED = ("ix_transitions_tenant_to_node_id", ["tenant_id", "to_node_id"])
_ADDED = (
    ("ix_transitions_tenant_to_node_id_recorded_at", ["tenant_id", "to_node_id", "recorded_at"]),
    (
        "ix_transitions_tenant_chunk_id_to_node_id_recorded_at",
        ["tenant_id", "chunk_id", "to_node_id", "recorded_at"],
    ),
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
