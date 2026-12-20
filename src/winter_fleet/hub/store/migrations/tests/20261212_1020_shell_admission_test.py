"""Old writers and rows cannot opt in implicitly, even across a migration retry."""

from datetime import UTC, datetime

import pytest
import sqlalchemy as sa

from tests.support.migrations.store_backends import MigratedHub
from tests.support.scaffolding import default_tenant, seed_chunk, seed_graph, stamp
from winter_fleet.hub.store import schema as s

pytestmark = pytest.mark.component
_PARENT = "20261212_1010"
_REVISION = "20261212_1020"


def _seed_route(engine: sa.Engine) -> None:
    now = datetime(2026, 12, 12, tzinfo=UTC)
    with engine.begin() as conn:
        seed_graph(conn, "gr", at=now)
        seed_chunk(conn, "ch", graph_id="gr", at=now)
        conn.execute(
            s.runner_registrations.insert().values(
                stamp(
                    s.runner_registrations,
                    runner_id="r",
                    name="runner",
                    added_at=now,
                    workspace_id="ws",
                    registered_at=now,
                )
            )
        )
        conn.execute(
            s.route_created.insert().values(
                stamp(
                    s.route_created,
                    route_id="route",
                    chunk_id="ch",
                    runner_id="r",
                    workspace_id="ws",
                    created_at=now,
                    seq=1,
                )
            )
        )


def test_existing_registration_and_route_survive_upgrade_retry_and_downgrade(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    tenant = default_tenant(engine)
    _seed_route(engine)
    with engine.begin() as conn:
        # An interrupted upgrade already installed the first column.
        conn.execute(sa.text("ALTER TABLE runner_registrations ADD COLUMN shell_checks BOOLEAN NOT NULL DEFAULT false"))
    for _ in range(2):
        runner.upgrade(_REVISION)
        with engine.connect() as conn:
            for table in (s.runner_registrations, s.route_created):
                assert conn.scalar(sa.select(table.c.shell_checks).where(table.c.tenant_id == tenant)) is False
        runner.downgrade(_PARENT)
        with engine.connect() as conn:
            for table in (s.runner_registrations, s.route_created):
                assert "shell_checks" not in {col["name"] for col in sa.inspect(conn).get_columns(table.name)}
                query = sa.select(table.c.runner_id, table.c.workspace_id).where(table.c.tenant_id == tenant)
                assert conn.execute(query).one() == ("r", "ws")


def test_refused_downgrade_past_shell_mode_preserves_admission_on_upgrade(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_REVISION)
    tenant = default_tenant(engine)
    _seed_route(engine)
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO graph_nodes (graph_id,node_id,name,executor,session,judged_by,checks,mode,tenant_id)"
                " VALUES ('gr','nd_1','shell','runner','resume','worker','[]','shell',:tenant)"
            ),
            {"tenant": tenant},
        )
        for table in (s.runner_registrations, s.route_created):
            conn.execute(table.update().where(table.c.tenant_id == tenant).values(shell_checks=True))

    with pytest.raises(RuntimeError, match="shell node nd_1"):
        runner.downgrade("20261212_1000")
    runner.upgrade(_REVISION)
    with engine.connect() as conn:
        for table in (s.runner_registrations, s.route_created):
            assert conn.scalar(sa.select(table.c.shell_checks).where(table.c.tenant_id == tenant)) is True
