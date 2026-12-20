"""Widening a supervisor's start ticks keeps its rows, and a value past 32 bits refuses the way back."""

import pytest
import sqlalchemy as sa

from tests.support.migrations.store_backends import RunnerHost
from tests.support.runner_scope_seeding import T0
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.foundation.store.migrations import MigrationRefused
from winter_fleet.runner import runtime

pytestmark = pytest.mark.component
_PARENT = "20261214_1100_produces_nudges"
_REVISION = "20261219_1000_shell_start_ticks_bigint"
_TABLE = "shell_attempt_events"
_INT32_MAX = 2**31 - 1


def _insert(engine: sa.Engine, lease_id: str, start_ticks: int) -> None:
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO shell_attempt_events (runner_id, lease_id, kind, at, start_ticks) "
                "VALUES ('r', :lease, 'running', :at, :ticks)"
            ),
            {"lease": lease_id, "at": T0.isoformat(), "ticks": start_ticks},
        )


def _rows(engine: sa.Engine) -> list[tuple[str, int]]:
    with engine.connect() as conn:
        rows = conn.execute(sa.text("SELECT lease_id, start_ticks FROM shell_attempt_events ORDER BY lease_id"))
        return [(row.lease_id, row.start_ticks) for row in rows]


def _is_wide(engine: sa.Engine) -> bool:
    types = {column["name"]: column["type"] for column in sa.inspect(engine).get_columns(_TABLE)}
    return isinstance(types["start_ticks"], sa.BigInteger)


def test_start_ticks_widen_and_only_a_value_past_32_bits_refuses_the_downgrade(runner_host: RunnerHost) -> None:
    config = runner_host(_PARENT)
    migration = runtime.migration_runner(config)
    engine = create_engine_from_url(config.db_url)
    try:
        _insert(engine, "a", _INT32_MAX)
        migration.upgrade(_REVISION)
        assert _is_wide(engine)
        _insert(engine, "b", _INT32_MAX + 1)
        assert _rows(engine) == [("a", _INT32_MAX), ("b", _INT32_MAX + 1)]

        with pytest.raises(MigrationRefused, match="past 32 bits"):
            migration.downgrade(_PARENT)
        assert migration.current_revision() == _REVISION and _is_wide(engine)

        with engine.begin() as conn:
            conn.execute(sa.text("DELETE FROM shell_attempt_events WHERE lease_id = 'b'"))
        migration.downgrade(_PARENT)
        assert not _is_wide(engine)
        assert _rows(engine) == [("a", _INT32_MAX)]
        inspector = sa.inspect(engine)
        assert [index["name"] for index in inspector.get_indexes(_TABLE)] == ["ix_shell_attempt_events_lease"]
        assert inspector.get_pk_constraint(_TABLE)["constrained_columns"] == ["runner_id", "lease_id", "kind"]
    finally:
        engine.dispose()


@pytest.mark.migration_backend_only(
    "sqlite", reason="PostgreSQL DDL is transactional, so only SQLite keeps a partial migration"
)
@pytest.mark.parametrize("up", [True, False], ids=["upgrade", "downgrade"])
def test_a_run_interrupted_mid_copy_completes_when_retried(runner_host: RunnerHost, up: bool) -> None:
    config = runner_host(_PARENT if up else _REVISION)
    migration = runtime.migration_runner(config)
    engine = create_engine_from_url(config.db_url)
    try:
        _insert(engine, "a", 7)
        with engine.begin() as conn:
            conn.execute(sa.text("CREATE TABLE _alembic_tmp_shell_attempt_events (lease_id VARCHAR)"))
        if up:
            migration.upgrade(_REVISION)
        else:
            migration.downgrade(_PARENT)
        assert _is_wide(engine) is up
        assert _rows(engine) == [("a", 7)]
        assert not sa.inspect(engine).has_table("_alembic_tmp_shell_attempt_events")
    finally:
        engine.dispose()
