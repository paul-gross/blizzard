"""An existing lease reads no wall-clock limit, and keeps its frozen bounds across both directions."""

import pytest
import sqlalchemy as sa

from tests.support.migrations.store_backends import RunnerHost
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.runner import runtime

pytestmark = pytest.mark.component
_PARENT = "20261213_1000_check_timeout"
_REVISION = "20261214_1000_lease_time_limit"


def test_existing_lease_has_no_time_limit(runner_host: RunnerHost) -> None:
    config = runner_host(_PARENT)
    migration = runtime.migration_runner(config)
    engine = create_engine_from_url(config.db_url)
    try:
        with engine.begin() as conn:
            conn.execute(
                sa.text(
                    "INSERT INTO lease_context (runner_id, lease_id, chunk_id, graph_id, node_id, node_name, "
                    "retries_max, checks_timeout_seconds, recorded_at) "
                    "VALUES ('r','l','c','g','n','build',5,42,'2026-01-01 00:00:00')"
                )
            )
        migration.upgrade(_REVISION)
        with engine.connect() as conn:
            assert conn.execute(
                sa.text("SELECT checks_timeout_seconds, time_limit_seconds FROM lease_context")
            ).all() == [(42, None)]
        migration.downgrade(_PARENT)
        assert "time_limit_seconds" not in {c["name"] for c in sa.inspect(engine).get_columns("lease_context")}
        with engine.connect() as conn:
            assert conn.execute(sa.text("SELECT checks_timeout_seconds FROM lease_context")).scalar_one() == 42
    finally:
        engine.dispose()


@pytest.mark.migration_backend_only(
    "sqlite", reason="PostgreSQL DDL is transactional, so only SQLite keeps a partial downgrade"
)
@pytest.mark.parametrize(
    "partial",
    [
        "ALTER TABLE lease_context DROP COLUMN time_limit_seconds",
        "CREATE TABLE _alembic_tmp_lease_context (lease_id VARCHAR)",
    ],
    ids=["column-gone", "stale-copy"],
)
def test_a_downgrade_re_run_from_a_partial_state_completes(runner_host: RunnerHost, partial: str) -> None:
    config = runner_host(_REVISION)
    migration = runtime.migration_runner(config)
    engine = create_engine_from_url(config.db_url)
    try:
        with engine.begin() as conn:
            conn.execute(
                sa.text(
                    "INSERT INTO lease_context (runner_id, lease_id, chunk_id, graph_id, node_id, node_name, "
                    "retries_max, recorded_at) VALUES ('r','l','c','g','n','build',5,'2026-01-01 00:00:00')"
                )
            )
            conn.execute(sa.text(partial))
        migration.downgrade(_PARENT)
        assert migration.current_revision() == _PARENT
        inspector = sa.inspect(engine)
        assert not inspector.has_table("_alembic_tmp_lease_context")
        assert "time_limit_seconds" not in {c["name"] for c in inspector.get_columns("lease_context")}
        with engine.connect() as conn:
            assert conn.execute(sa.text("SELECT lease_id, retries_max FROM lease_context")).all() == [("l", 5)]
    finally:
        engine.dispose()
