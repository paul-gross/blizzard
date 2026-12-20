"""The no-CI grace leaves old repositories unset and walks back down."""

import pytest
import sqlalchemy as sa

from tests.support.migrations.project_columns_migration import insert, query
from tests.support.migrations.store_backends import MigratedHub

pytestmark = [pytest.mark.component]
_PARENT = "20261212_1030"
_REVISION = "20261213_0900_no_ci_grace"
_TABLES = ("repositories", "flow_submission_terms")


def _columns(engine: sa.Engine, table: str) -> set[str]:
    return {str(column["name"]) for column in sa.inspect(engine).get_columns(table)}


def test_upgrade_leaves_existing_rows_unset_and_is_reversible(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    tenant = "ten_grace"
    insert(engine, "tenants", [{"tenant_id": tenant, "name": "grace"}])
    insert(engine, "forges", [{"tenant_id": tenant, "forge_id": "frg_a"}])
    insert(engine, "secrets", [{"tenant_id": tenant, "name": "token"}])
    credential = dict[str, object](tenant_id=tenant, credential_id="cred_a", forge_id="frg_a")
    insert(engine, "credentials", [{**credential, "secret_name": "token"}])
    insert(engine, "repositories", [{**credential, "repository_id": "repo_a"}])
    runner.upgrade(_REVISION)
    assert query(engine, "SELECT no_ci_grace_seconds FROM repositories WHERE tenant_id = :t", t=tenant) == [(None,)]
    assert all("no_ci_grace_seconds" in _columns(engine, table) for table in _TABLES)
    runner.downgrade(_PARENT)
    assert not any("no_ci_grace_seconds" in _columns(engine, table) for table in _TABLES)
    runner.upgrade(_REVISION)
