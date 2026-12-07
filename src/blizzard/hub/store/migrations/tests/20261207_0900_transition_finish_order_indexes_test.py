"""The finish-order revision swaps one ``transitions`` index for two, safely rerun and reversible."""

from pathlib import Path

import pytest
import sqlalchemy as sa

from tests.support.migrations.store_migrations import schema_snapshot
from tests.support.scaffolding import migrate_to

pytestmark = pytest.mark.component

_PARENT = "20261129_0900_subscription_fingerprint"
_REVISION = "20261207_0900_transition_finish_order_indexes"
_REPLACED = "ix_transitions_tenant_to_node_id"
_ADDED = {
    "ix_transitions_tenant_to_node_id_recorded_at": ["tenant_id", "to_node_id", "recorded_at"],
    "ix_transitions_tenant_chunk_id_to_node_id_recorded_at": ["tenant_id", "chunk_id", "to_node_id", "recorded_at"],
}


def _indexes(engine: sa.Engine) -> dict[str | None, list[str | None]]:
    return {index["name"]: list(index["column_names"]) for index in sa.inspect(engine).get_indexes("transitions")}


def _assert_upgraded(engine: sa.Engine) -> None:
    indexes = _indexes(engine)
    assert _REPLACED not in indexes
    assert {name: indexes.get(name) for name in _ADDED} == _ADDED


def test_upgrade_rerun_and_downgrade(tmp_path: Path) -> None:
    runner, engine = migrate_to(tmp_path, _PARENT)
    before = schema_snapshot(engine, exemptions={}, name_exemptions={})
    assert _indexes(engine)[_REPLACED] == ["tenant_id", "to_node_id"]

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
