"""The opt-in defaults old repositories and captured terms to strict CI."""

import pytest
import sqlalchemy as sa

from tests.support.migrations.historical_hub_cases import seed_chunk, seed_repository
from tests.support.migrations.project_columns_migration import insert
from tests.support.migrations.store_backends import MigratedHub

pytestmark = [pytest.mark.component]
_PARENT = "20261109_0900_urgency_references"
_REVISION = "20261111_0900_allow_no_ci"


def test_upgrade_defaults_existing_rows_and_is_reversible(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    tenant, project = seed_repository(engine)
    seed_chunk(engine, tenant, project)
    insert(engine, "flow_submissions", [{"submission_id": "submission", "chunk_id": "chunk", "tenant_id": tenant}])
    insert(
        engine,
        "flow_submission_terms",
        [
            {
                "submission_id": "submission",
                "tenant_id": tenant,
                "repository_id": "repo",
                "landing_policy": "merge-on-checks",
            }
        ],
    )
    runner.upgrade(_REVISION)
    with engine.connect() as conn:
        for table in ("repositories", "flow_submission_terms"):
            assert conn.execute(sa.text(f"SELECT allow_no_ci FROM {table}")).scalar_one() == 0
    runner.downgrade(_PARENT)
    runner.upgrade(_REVISION)
