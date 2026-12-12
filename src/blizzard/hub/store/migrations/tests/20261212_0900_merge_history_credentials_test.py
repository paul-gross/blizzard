"""Both deployed branches can cross the merge and round-trip to their common parent."""

from pathlib import Path

import pytest
import sqlalchemy as sa

from tests.support.scaffolding import migrate_to

pytestmark = pytest.mark.component


@pytest.mark.parametrize("branch", ["20261210_1000_target_history", "20261211_0900_credential_references_required"])
def test_each_branch_reaches_the_combined_schema(tmp_path: Path, branch: str) -> None:
    migration, engine = migrate_to(tmp_path, branch)
    migration.upgrade("head")
    inspector = sa.inspect(engine)
    assert "history" in {c["name"] for c in inspector.get_columns("repositories")}
    assert "history" in {c["name"] for c in inspector.get_columns("chunk_repository_targets")}
    assert "effort" in {c["name"] for c in inspector.get_columns("usage_facts")}
    for table in ("repositories", "work_sources"):
        columns = {c["name"]: c for c in inspector.get_columns(table)}
        assert "secret_name" not in columns
        assert not columns["credential_id"]["nullable"]
    migration.downgrade("20261206_0900_chunk_demand")
    migration.upgrade("head")
    engine.dispose()
