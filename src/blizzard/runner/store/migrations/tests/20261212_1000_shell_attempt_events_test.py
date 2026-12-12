"""The runner journal can only be removed after the last shell attempt closes."""

from pathlib import Path

import pytest
import sqlalchemy as sa

from blizzard.foundation.store.engine import create_engine_from_url
from blizzard.runner import runtime
from tests.support.config_inputs import init_host
from tests.support.runner_scope_seeding import T0

pytestmark = pytest.mark.component
_PARENT = "20261212_1000_merge_history_usage"
_REVISION = "20261212_1000_shell_attempt_events"


def test_shell_event_round_trip_and_active_lease_guard(tmp_path: Path) -> None:
    config = init_host(tmp_path)
    migration = runtime.migration_runner(config)
    engine = create_engine_from_url(config.db_url)
    migration.downgrade(_PARENT)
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
