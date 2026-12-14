"""The work-source hold and timeout leave old sources unset and walk back down."""

import pytest
import sqlalchemy as sa

from tests.support.migrations.project_columns_migration import insert, query
from tests.support.migrations.store_backends import MigratedHub

pytestmark = [pytest.mark.component]
_PARENT = "20261213_1000"
_REVISION = "20261213_1200_work_source_reads"
_COLUMNS = {"held_for_seconds", "timeout_seconds"}


def _columns(engine: sa.Engine) -> set[str]:
    return {str(column["name"]) for column in sa.inspect(engine).get_columns("work_sources")}


def test_upgrade_leaves_existing_sources_unset_and_is_reversible(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    tenant = "ten_reads"
    insert(engine, "tenants", [{"tenant_id": tenant, "name": "reads"}])
    insert(engine, "forges", [{"tenant_id": tenant, "forge_id": "frg_a"}])
    insert(engine, "secrets", [{"tenant_id": tenant, "name": "token"}])
    credential = dict[str, object](tenant_id=tenant, credential_id="cred_a", forge_id="frg_a")
    insert(engine, "credentials", [{**credential, "secret_name": "token"}])
    insert(engine, "work_sources", [{**credential, "work_source_id": "wsrc_a"}])
    runner.upgrade(_REVISION)
    held = "SELECT held_for_seconds, timeout_seconds FROM work_sources WHERE tenant_id = :t"
    assert query(engine, held, t=tenant) == [(None, None)]
    assert _columns(engine) >= _COLUMNS
    runner.downgrade(_PARENT)
    assert not _COLUMNS & _columns(engine)
    runner.upgrade(_REVISION)
