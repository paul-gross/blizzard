"""A graph node's nudge count leaves existing nodes unset and walks back down."""

import pytest
import sqlalchemy as sa

from tests.support.migrations.project_columns_migration import insert, query
from tests.support.migrations.store_backends import MigratedHub

pytestmark = [pytest.mark.component]
_PARENT = "20261214_1300_node_time_limit"
_REVISION = "20261214_1400_node_nudges"


def _columns(engine: sa.Engine) -> set[str]:
    return {str(column["name"]) for column in sa.inspect(engine).get_columns("graph_nodes")}


def test_upgrade_leaves_existing_nodes_unset_and_is_reversible(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    tenant = "ten_nudges"
    insert(engine, "tenants", [{"tenant_id": tenant, "name": "nudges"}])
    insert(engine, "graphs", [{"tenant_id": tenant, "graph_id": "gr_a"}])
    insert(engine, "graph_nodes", [{"tenant_id": tenant, "graph_id": "gr_a", "node_id": "nd_a"}])
    runner.upgrade(_REVISION)
    assert query(engine, "SELECT nudges FROM graph_nodes WHERE tenant_id = :t", t=tenant) == [(None,)]
    runner.downgrade(_PARENT)
    assert "nudges" not in _columns(engine)
    runner.upgrade(_REVISION)
    assert "nudges" in _columns(engine)
