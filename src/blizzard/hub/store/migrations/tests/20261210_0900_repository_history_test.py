"""Existing repositories and older writers default to unrestricted history."""

import pytest
import sqlalchemy as sa

from tests.support.migrations.project_columns_migration import insert
from tests.support.migrations.store_backends import MigratedHub
from tests.support.scaffolding import default_tenant

pytestmark = pytest.mark.component
_PARENT = "20261207_0900_transition_finish_order_indexes"
_REVISION = "20261210_0900_repository_history"


def test_existing_and_old_writer_rows_default_and_downgrade(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    tenant = str(default_tenant(engine))
    insert(engine, "forges", [{"forge_id": "f", "tenant_id": tenant, "slug": "f", "kind": "github"}])
    insert(engine, "secrets", [{"name": "s", "tenant_id": tenant}])
    insert(
        engine,
        "repositories",
        [
            {
                "repository_id": "r",
                "slug": "r",
                "owner": "o",
                "repo": "r",
                "base_branch": "main",
                "secret_name": "s",
                "tenant_id": tenant,
                "forge_id": "f",
            }
        ],
    )
    runner.upgrade(_REVISION)
    with engine.begin() as conn:
        assert conn.execute(sa.text("SELECT history FROM repositories")).scalar_one() == "any"
        conn.execute(sa.text("UPDATE repositories SET history = 'linear'"))
    runner.downgrade(_PARENT)
    runner.upgrade(_REVISION)
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT history FROM repositories")).scalar_one() == "any"
