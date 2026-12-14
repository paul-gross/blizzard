"""Adding the node time limit leaves an existing node unbounded and drops cleanly."""

from datetime import UTC, datetime

import pytest
import sqlalchemy as sa

from tests.support.migrations.store_backends import MigratedHub
from tests.support.scaffolding import default_tenant

pytestmark = [pytest.mark.component]

_PARENT = "20261214_1200"
_LIMIT = "20261214_1300"


def _columns(engine: sa.Engine) -> set[str]:
    return {str(c["name"]) for c in sa.inspect(engine).get_columns("graph_nodes")}


def test_existing_node_reads_null_and_downgrade_drops_the_column(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    tenant = default_tenant(engine)
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO graphs (graph_id,name,entry_node_id,definition_yaml,created_at,tenant_id)"
                " VALUES ('gr_old','old','nd_old','original YAML',:at,:tenant)"
            ),
            {"at": datetime(2026, 12, 13, tzinfo=UTC), "tenant": tenant},
        )
        conn.execute(
            sa.text(
                "INSERT INTO graph_nodes (graph_id,node_id,name,executor,session,judged_by,checks_timeout,tenant_id)"
                " VALUES ('gr_old','nd_old','old','runner','resume','worker',33,:tenant)"
            ),
            {"tenant": tenant},
        )
    runner.upgrade(_LIMIT)
    with engine.connect() as conn:
        assert conn.scalar(sa.text("SELECT time_limit_seconds FROM graph_nodes WHERE node_id='nd_old'")) is None
    runner.downgrade(_PARENT)
    assert "time_limit_seconds" not in _columns(engine)
    with engine.connect() as conn:
        assert conn.scalar(sa.text("SELECT checks_timeout FROM graph_nodes WHERE node_id='nd_old'")) == 33
