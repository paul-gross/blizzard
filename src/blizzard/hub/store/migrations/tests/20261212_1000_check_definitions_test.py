"""Old owners survive the revision in both directions; never discard a command on downgrade."""

from pathlib import Path

import pytest
import sqlalchemy as sa

from tests.support.migrations.project_columns_migration import insert, query
from tests.support.migrations.store_migrations import schema_snapshot
from tests.support.scaffolding import migrate_to

pytestmark = pytest.mark.component
_PARENT = "20261212_0900_merge_history_credentials"
_REVISION = "20261212_1000"


def test_upgrade_existing_owners_and_downgrade_only_when_empty(tmp_path: Path) -> None:
    runner, engine = migrate_to(tmp_path, _PARENT)
    before = schema_snapshot(engine, exemptions={}, name_exemptions={})
    tenant = "ten_checks"
    insert(engine, "tenants", [{"tenant_id": tenant, "name": "checks"}])
    insert(engine, "forges", [{"tenant_id": tenant, "forge_id": "frg_a"}])
    insert(engine, "secrets", [{"tenant_id": tenant, "name": "token"}])
    credential = dict[str, object](tenant_id=tenant, credential_id="cred_a", forge_id="frg_a")
    insert(engine, "credentials", [{**credential, "secret_name": "token"}])
    insert(engine, "repositories", [{**credential, "repository_id": "repo_a", "revision": 7}])
    insert(engine, "projects", [{"tenant_id": tenant, "project_id": "proj_a", "revision": 7}])
    link = dict[str, object](tenant_id=tenant, project_id="proj_a", repository_id="repo_a", revision=7)
    insert(engine, "project_repository_links", [link])
    runner.upgrade(_REVISION)
    owners = ("repositories", "projects", "project_repository_links")
    for table in owners:
        assert query(
            engine, f"SELECT revision, checks_revision, check_definitions FROM {table} WHERE tenant_id = :t", t=tenant
        ) == [(7, 0, "[]")]
    with engine.begin() as conn:
        conn.execute(
            sa.text("UPDATE projects SET check_definitions = :checks WHERE tenant_id = :t"),
            {"checks": '[{"slug":"test","command":"test"}]', "t": tenant},
        )
    with pytest.raises(RuntimeError, match="Remove all checks"):
        runner.downgrade(_PARENT)
    with engine.begin() as conn:
        conn.execute(sa.text("UPDATE projects SET check_definitions = '[]' WHERE tenant_id = :t"), {"t": tenant})
    runner.downgrade(_PARENT)
    assert schema_snapshot(engine, exemptions={}, name_exemptions={}) == before
    for table in owners:
        assert query(engine, f"SELECT revision FROM {table} WHERE tenant_id = :t", t=tenant) == [(7,)]
    engine.dispose()
