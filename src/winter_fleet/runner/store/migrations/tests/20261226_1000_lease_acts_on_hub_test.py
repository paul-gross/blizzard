"""A lease already minted reads as one whose step does not act on the hub, and only that column comes and goes."""

import pytest
import sqlalchemy as sa

from tests.support.migrations.store_backends import RunnerHost
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.runner import runtime

pytestmark = pytest.mark.component
_PARENT = "20261225_1000_sign_in_checks"
_REVISION = "20261226_1000_lease_acts_on_hub"
_INSERT = sa.text(
    "INSERT INTO leases (lease_id, chunk_id, epoch, created_at, runner_id)"
    " VALUES ('lease_1', 'ch_1', 3, '2026-12-26 00:00:00', 'rn_1')"
)
_KEPT = sa.text("SELECT lease_id, chunk_id, epoch, runner_id FROM leases")


def _columns(engine: sa.Engine) -> set[str]:
    return {column["name"] for column in sa.inspect(engine).get_columns("leases")}


def test_a_minted_lease_reads_false_and_only_the_column_comes_and_goes(runner_host: RunnerHost) -> None:
    config = runner_host(_PARENT)
    migration = runtime.migration_runner(config)
    engine = create_engine_from_url(config.db_url)
    try:
        parent = _columns(engine)
        with engine.begin() as conn:
            conn.execute(_INSERT)
        migration.upgrade(_REVISION)
        assert _columns(engine) == parent | {"acts_on_hub"}
        with engine.begin() as conn:
            assert not conn.execute(sa.text("SELECT acts_on_hub FROM leases")).scalar_one()
            assert conn.execute(_KEPT).all() == [("lease_1", "ch_1", 3, "rn_1")]
            conn.execute(sa.text("UPDATE leases SET acts_on_hub = :acting"), {"acting": True})
        migration.downgrade(_PARENT)
        assert _columns(engine) == parent
        with engine.connect() as conn:
            assert conn.execute(_KEPT).all() == [("lease_1", "ch_1", 3, "rn_1")]
    finally:
        engine.dispose()


@pytest.mark.migration_backend_only(
    "sqlite", reason="PostgreSQL DDL is transactional, so only SQLite keeps a partial migration"
)
def test_each_direction_completes_over_a_partial_run(runner_host: RunnerHost) -> None:
    config = runner_host(_REVISION)
    migration = runtime.migration_runner(config)
    engine = create_engine_from_url(config.db_url)
    try:
        with engine.begin() as conn:
            conn.execute(_INSERT)
            conn.execute(sa.text("CREATE TABLE _alembic_tmp_leases (lease_id TEXT)"))
        migration.downgrade(_PARENT)
        assert "acts_on_hub" not in _columns(engine)
        assert "_alembic_tmp_leases" not in sa.inspect(engine).get_table_names()
        with engine.begin() as conn:
            conn.execute(sa.text("ALTER TABLE leases ADD COLUMN acts_on_hub BOOLEAN DEFAULT 0 NOT NULL"))
        migration.upgrade(_REVISION)
        assert migration.current_revision() == _REVISION
        with engine.connect() as conn:
            assert conn.execute(_KEPT).all() == [("lease_1", "ch_1", 3, "rn_1")]
    finally:
        engine.dispose()
