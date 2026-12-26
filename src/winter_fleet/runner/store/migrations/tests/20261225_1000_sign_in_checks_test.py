"""Sign-in check rows start empty and leave the host's existing facts intact."""

import pytest
import sqlalchemy as sa

from tests.support.migrations.store_backends import RunnerHost
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.runner import runtime

pytestmark = pytest.mark.component
_PARENT = "20261219_1000_shell_start_ticks_bigint"
_REVISION = "20261225_1000_sign_in_checks"


def test_only_sign_in_check_rows_come_and_go(runner_host: RunnerHost) -> None:
    config = runner_host(_PARENT)
    migration = runtime.migration_runner(config)
    engine = create_engine_from_url(config.db_url)
    counters = sa.text("SELECT runner_id, lane, last_seq FROM outbox_counters")
    try:
        parent = set(sa.inspect(engine).get_table_names())
        with engine.begin() as conn:
            conn.execute(sa.text("INSERT INTO outbox_counters (runner_id, lane, last_seq) VALUES ('r', 'outbound', 7)"))
        migration.upgrade(_REVISION)
        assert set(sa.inspect(engine).get_table_names()) == parent | {"sign_in_checks"}
        with engine.begin() as conn:
            assert conn.execute(counters).all() == [("r", "outbound", 7)]
            assert conn.execute(sa.text("SELECT count(*) FROM sign_in_checks")).scalar_one() == 0
            conn.execute(sa.text("INSERT INTO sign_in_checks (user_id, role) VALUES ('usr_1', 'guest')"))
        migration.downgrade(_PARENT)
        assert set(sa.inspect(engine).get_table_names()) == parent
        with engine.connect() as conn:
            assert conn.execute(counters).all() == [("r", "outbound", 7)]
    finally:
        engine.dispose()


@pytest.mark.migration_backend_only(
    "sqlite", reason="PostgreSQL DDL is transactional, so only SQLite keeps a partial downgrade"
)
def test_a_downgrade_re_run_after_the_table_is_gone_completes(runner_host: RunnerHost) -> None:
    config = runner_host(_REVISION)
    migration = runtime.migration_runner(config)
    engine = create_engine_from_url(config.db_url)
    try:
        expected = set(sa.inspect(engine).get_table_names()) - {"sign_in_checks"}
        with engine.begin() as conn:
            conn.execute(sa.text("INSERT INTO outbox_counters (runner_id, lane, last_seq) VALUES ('r', 'outbound', 7)"))
            conn.execute(sa.text("DROP TABLE sign_in_checks"))
        migration.downgrade(_PARENT)
        assert migration.current_revision() == _PARENT
        assert set(sa.inspect(engine).get_table_names()) == expected
        with engine.connect() as conn:
            assert conn.execute(sa.text("SELECT last_seq FROM outbox_counters")).scalar_one() == 7
    finally:
        engine.dispose()
