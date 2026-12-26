"""The hub-settings revision preserves tenant data across an upgrade and downgrade."""

from __future__ import annotations

import pytest
import sqlalchemy as sa

from tests.support.migrations.project_columns_migration import insert
from tests.support.migrations.store_backends import MigratedHub
from tests.support.migrations.store_migrations import schema_snapshot
from winter_fleet.hub.store.schema import hub_setting_changes, tenants

pytestmark = pytest.mark.component

_PARENT = "20261111_1000_chunk_repository_targets"
_REVISION = "20261112_0900_hub_settings"
_TENANT = "ten_retained"


def test_the_downgrade_restores_the_parent_store_and_keeps_tenant_data(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    # Seeded over the columns the store has at this revision, not those the live schema declares.
    insert(engine, "tenants", [{"tenant_id": _TENANT, "name": "retained"}])
    insert(engine, "urgencies", [{"urgency_id": "urg_retained", "tenant_id": _TENANT, "slug": "standard"}])
    insert(engine, "tenant_settings", [{"tenant_id": _TENANT, "default_urgency_id": "urg_retained"}])
    before = schema_snapshot(engine, exemptions={}, name_exemptions={})
    runner.upgrade(_REVISION)

    runner.downgrade(_PARENT)

    assert schema_snapshot(engine, exemptions={}, name_exemptions={}) == before
    runner.upgrade(_REVISION)
    with engine.connect() as conn:
        assert conn.execute(sa.select(tenants.c.name).where(tenants.c.tenant_id == _TENANT)).scalar_one() == "retained"
        assert conn.execute(sa.select(sa.func.count()).select_from(hub_setting_changes)).scalar_one() == 0
