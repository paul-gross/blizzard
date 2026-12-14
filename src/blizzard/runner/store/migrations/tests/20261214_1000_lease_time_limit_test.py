"""An existing lease reads no wall-clock limit, and keeps its frozen bounds across both directions."""

import pytest
import sqlalchemy as sa

from blizzard.foundation.store.engine import create_engine_from_url
from blizzard.runner import runtime
from tests.support.migrations.store_backends import RunnerHost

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
