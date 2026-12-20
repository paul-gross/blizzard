"""CLI migration across a merge revision's branch heads."""

from pathlib import Path

import pytest
from sqlalchemy import create_engine

from tests.support.runner_init_fakes import init_runner
from winter_fleet.cli.main import blizzard
from winter_fleet.foundation.store.internal.store_status_reader import SqlAlchemyStoreStatusReader
from winter_fleet.foundation.store.migrations import MigrationRunner, RevisionMismatchError
from winter_fleet.hub.store import MIGRATIONS_DIR as HUB_TREE
from winter_fleet.runner.store import MIGRATIONS_DIR as RUNNER_TREE


@pytest.mark.parametrize(
    ("daemon", "tree", "db", "target", "other"),
    [
        ("hub", HUB_TREE, "hub.db", "20261210_1000_target_history", "20261211_0900_credential_references_required"),
        ("runner", RUNNER_TREE, "host.db", "20261210_1000_binding_history", "20261210_1000_usage_effort"),
    ],
)
def test_migrate_from_branch_heads(daemon: str, tree: Path, db: str, target: str, other: str, tmp_path: Path) -> None:
    cli = init_runner()
    root = tmp_path / daemon
    initialized = cli.invoke(blizzard, [daemon, "init", str(root)])
    assert initialized.exit_code == 0, (initialized.output, initialized.exception)
    prefix = [daemon, "migrate", "--dir", str(root)]
    down = cli.invoke(blizzard, [*prefix, "--down", target])
    assert down.exit_code == 0, (down.output, down.exception)

    url = f"sqlite:///{root / 'data' / db}"
    migrations = MigrationRunner(tree, url)
    heads = ", ".join(sorted((target, other)))
    assert migrations.current_revision() == heads
    assert not migrations.is_current()
    with pytest.raises(RevisionMismatchError, match=target):
        migrations.check_current(store=daemon, remedy="migrate")
    assert migrations.reaches(heads, target)
    assert migrations.reaches(heads, other)
    engine = create_engine(url)
    try:
        status = SqlAlchemyStoreStatusReader(engine).read_status()
        assert status.reachable and status.revision == heads
    finally:
        engine.dispose()

    up = cli.invoke(blizzard, prefix)
    assert up.exit_code == 0, (up.output, up.exception)
    assert migrations.is_current()
