"""A legacy event must never gain authority to reuse a binding from a generic receipt."""

from pathlib import Path

import pytest
import sqlalchemy as sa

from blizzard.foundation.store.engine import create_engine_from_url
from blizzard.runner import runtime
from tests.support.config_inputs import init_host
from tests.support.runner_scope_seeding import T0

pytestmark = pytest.mark.component
_PARENT = "20261212_1000_shell_attempt_events"
_REVISION = "20261212_1100_shell_incarnation"


def test_old_supervisor_is_unproven_and_active_proof_cannot_be_dropped(tmp_path: Path) -> None:
    config = init_host(tmp_path)
    migration = runtime.migration_runner(config)
    migration.downgrade(_PARENT)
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
