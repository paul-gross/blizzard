"""The runner journal can only be removed after the last shell attempt closes."""

import pytest
import sqlalchemy as sa

from tests.support.migrations.store_backends import RunnerHost
from tests.support.runner_scope_seeding import T0
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.runner import runtime

pytestmark = pytest.mark.component
_PARENT = "20261212_1000_merge_history_usage"
_REVISION = "20261212_1000_shell_attempt_events"


def test_shell_event_round_trip_and_active_lease_guard(runner_host: RunnerHost) -> None:
    config = runner_host(_PARENT)
    migration = runtime.migration_runner(config)
    engine = create_engine_from_url(config.db_url)
    assert not sa.inspect(engine).has_table("shell_attempt_events")
    migration.upgrade(_REVISION)
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO shell_attempt_events (runner_id, lease_id, kind, at) VALUES (:runner,'l','waiting',:at)"
            ),
            [{"runner": r, "at": T0.isoformat()} for r in ("r1", "r2")],
        )
    with pytest.raises(RuntimeError, match="Drain active shell"):
        migration.downgrade(_PARENT)
    with engine.begin() as conn:
        conn.execute(sa.text("DELETE FROM shell_attempt_events"))
    migration.downgrade(_PARENT)
    migration.upgrade(_REVISION)
    assert sa.inspect(engine).get_pk_constraint("shell_attempt_events")["constrained_columns"] == [
        "runner_id",
        "lease_id",
        "kind",
    ]
    engine.dispose()


@pytest.mark.migration_backend_only(
    "sqlite", reason="PostgreSQL DDL is transactional, so only SQLite keeps a partial downgrade"
)
def test_a_downgrade_re_run_after_the_table_is_gone_completes(runner_host: RunnerHost) -> None:
    config = runner_host(_REVISION)
    migration = runtime.migration_runner(config)
    engine = create_engine_from_url(config.db_url)
    try:
        expected = set(sa.inspect(engine).get_table_names()) - {"shell_attempt_events"}
        with engine.begin() as conn:
            conn.execute(sa.text("INSERT INTO outbox_counters (runner_id, lane, last_seq) VALUES ('r', 'outbound', 7)"))
            conn.execute(sa.text("DROP TABLE shell_attempt_events"))
        migration.downgrade(_PARENT)
        assert migration.current_revision() == _PARENT
        assert set(sa.inspect(engine).get_table_names()) == expected
        with engine.connect() as conn:
            assert conn.execute(sa.text("SELECT last_seq FROM outbox_counters")).scalar_one() == 7
    finally:
        engine.dispose()
