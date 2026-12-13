"""Adding the mode discriminator keeps pinned inline commands intact."""

from datetime import UTC, datetime

import pytest
import sqlalchemy as sa

from tests.support.migrations.store_backends import MigratedHub
from tests.support.scaffolding import default_tenant

pytestmark = [pytest.mark.component]

_PARENT = "20261212_1000"
_MODE = "20261212_1010"


def test_old_row_and_definition_survive_both_directions(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    tenant = default_tenant(engine)
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO graphs (graph_id,name,entry_node_id,definition_yaml,created_at,tenant_id)"
                " VALUES ('gr_old','old','nd_old','original YAML',:at,:tenant)"
            ),
            {"at": datetime(2026, 12, 12, tzinfo=UTC), "tenant": tenant},
        )
        conn.execute(
            sa.text(
                "INSERT INTO graph_nodes (graph_id,node_id,name,executor,session,judged_by,checks,checks_cwd,"
                "checks_timeout,tenant_id) VALUES ('gr_old','nd_old','old','runner','resume','worker',"
                "'[\"make test\"]','web',33,:tenant)"
            ),
            {"tenant": tenant},
        )
    runner.upgrade(_MODE)
    with engine.connect() as conn:
        assert conn.scalar(sa.text("SELECT mode FROM graph_nodes WHERE node_id='nd_old'")) is None
    runner.downgrade(_PARENT)
    with engine.connect() as conn:
        assert conn.execute(
            sa.text(
                "SELECT definition_yaml,checks,checks_cwd,checks_timeout FROM graphs JOIN graph_nodes USING(graph_id)"
                " WHERE node_id='nd_old'"
            )
        ).one() == ("original YAML", '["make test"]', "web", 33)
    runner.upgrade(_MODE)
    with engine.begin() as conn:
        conn.execute(sa.text("UPDATE graph_nodes SET mode='shell', checks='[]' WHERE node_id='nd_old'"))
    with pytest.raises(RuntimeError, match="shell node nd_old"):
        runner.downgrade(_PARENT)
    with engine.connect() as conn:
        assert conn.scalar(sa.text("SELECT mode FROM graph_nodes WHERE node_id='nd_old'")) == "shell"
