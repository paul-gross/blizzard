"""The event-log keyset revision swaps one ``event_log`` index for two, safely rerun and reversible."""

import pytest
import sqlalchemy as sa

from tests.support.migrations.store_backends import MigratedHub
from tests.support.migrations.store_migrations import schema_snapshot

pytestmark = pytest.mark.component

_PARENT = "20261214_1400_node_nudges"
_REVISION = "20261215_1000_event_log_keyset_indexes"
_REPLACED = "ix_event_log_tenant_recorded_at"
_ADDED = {
    "ix_event_log_tenant_recorded_at_id": ["tenant_id", "recorded_at", "id"],
    "ix_event_log_tenant_kind_recorded_at_id": ["tenant_id", "kind", "recorded_at", "id"],
}


def _indexes(engine: sa.Engine) -> dict[str | None, list[str | None]]:
    return {index["name"]: list(index["column_names"]) for index in sa.inspect(engine).get_indexes("event_log")}


def _assert_upgraded(engine: sa.Engine) -> None:
    indexes = _indexes(engine)
    assert _REPLACED not in indexes
    assert {name: indexes.get(name) for name in _ADDED} == _ADDED


def test_upgrade_rerun_and_downgrade(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    before = schema_snapshot(engine, exemptions={}, name_exemptions={})
    assert _indexes(engine)[_REPLACED] == ["tenant_id", "recorded_at"]

    runner.upgrade(_REVISION)
    _assert_upgraded(engine)

    # A rerun over indexes already swapped, as after an interrupted upgrade left unstamped.
    with engine.begin() as conn:
        conn.execute(sa.text("UPDATE alembic_version SET version_num=:revision"), {"revision": _PARENT})
    runner.upgrade(_REVISION)
    _assert_upgraded(engine)

    runner.downgrade(_PARENT)
    # The downgrade rerun over indexes already swapped back, likewise.
    with engine.begin() as conn:
        conn.execute(sa.text("UPDATE alembic_version SET version_num=:revision"), {"revision": _REVISION})
    runner.downgrade(_PARENT)
    assert schema_snapshot(engine, exemptions={}, name_exemptions={}) == before

    runner.upgrade(_REVISION)
    _assert_upgraded(engine)
