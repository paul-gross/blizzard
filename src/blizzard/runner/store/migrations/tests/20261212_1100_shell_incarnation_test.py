"""A legacy event must never gain authority to reuse a binding from a generic receipt."""

import pytest
import sqlalchemy as sa

from blizzard.foundation.store.engine import create_engine_from_url
from blizzard.runner import runtime
from tests.support.migrations.store_backends import RunnerHost
from tests.support.runner_scope_seeding import T0

pytestmark = pytest.mark.component
_PARENT = "20261212_1000_shell_attempt_events"
_REVISION = "20261212_1100_shell_incarnation"


def test_old_supervisor_is_unproven_and_active_proof_cannot_be_dropped(runner_host: RunnerHost) -> None:
    config = runner_host(_PARENT)
    migration = runtime.migration_runner(config)
    engine = create_engine_from_url(config.db_url)
    with engine.begin() as conn:
        conn.execute(
            sa.text("INSERT INTO shell_attempt_events (runner_id, lease_id, kind, at) VALUES ('r','l','running',:at)"),
            {"at": T0.isoformat()},
        )
    migration.upgrade(_REVISION)
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT incarnation FROM shell_attempt_events")).scalar_one() is None
    with pytest.raises(RuntimeError, match="Drain active shell supervisors"):
        migration.downgrade(_PARENT)
    with engine.begin() as conn:
        conn.execute(sa.text("DELETE FROM shell_attempt_events"))
    migration.downgrade(_PARENT)
    assert "incarnation" not in {c["name"] for c in sa.inspect(engine).get_columns("shell_attempt_events")}
    migration.upgrade(_REVISION)
    engine.dispose()


@pytest.mark.migration_backend_only(
    "sqlite", reason="PostgreSQL DDL is transactional, so only SQLite keeps a partial downgrade"
)
@pytest.mark.parametrize(
    "partial",
    [
        "ALTER TABLE shell_attempt_events DROP COLUMN incarnation",
        "CREATE TABLE _alembic_tmp_shell_attempt_events (lease_id VARCHAR)",
        "DROP TABLE shell_attempt_events",
    ],
    ids=["column-gone", "stale-copy", "table-gone"],
)
def test_a_downgrade_re_run_from_a_partial_state_completes(runner_host: RunnerHost, partial: str) -> None:
    config = runner_host(_REVISION)
    migration = runtime.migration_runner(config)
    engine = create_engine_from_url(config.db_url)
    try:
        table_gone = partial.startswith("DROP TABLE")
        with engine.begin() as conn:
            conn.execute(
                sa.text(
                    "INSERT INTO shell_attempt_events (runner_id, lease_id, kind, at) VALUES ('r','l','admitted',:at)"
                ),
                {"at": T0.isoformat()},
            )
            conn.execute(sa.text(partial))
        migration.downgrade(_PARENT)
        assert migration.current_revision() == _PARENT
        inspector = sa.inspect(engine)
        assert not inspector.has_table("_alembic_tmp_shell_attempt_events")
        assert inspector.has_table("shell_attempt_events") is not table_gone
        if not table_gone:
            assert "incarnation" not in {c["name"] for c in inspector.get_columns("shell_attempt_events")}
            with engine.connect() as conn:
                assert conn.execute(sa.text("SELECT lease_id, kind FROM shell_attempt_events")).all() == [
                    ("l", "admitted")
                ]
    finally:
        engine.dispose()
