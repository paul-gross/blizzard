"""Upgrading preserves chronological order, including ties, and a replay preserves explicit positions."""

from datetime import UTC, datetime

import pytest
import sqlalchemy as sa

from tests.support.migrations.store_backends import MigratedHub
from tests.support.migrations.store_migrations import schema_snapshot
from tests.support.scaffolding import default_tenant, hub_store_connections
from winter_fleet.hub.domain.runners.host_enrollment import HostOrderService
from winter_fleet.hub.store.internal.host_registry_store import HostRegistryStore
from winter_fleet.hub.store.transactions import HubTransactions

pytestmark = pytest.mark.component
_PARENT = "20261225_1000_end_marks"
_REVISION = "20261225_1000_host_order"


def test_host_order_upgrade_replay_and_downgrade(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    before = schema_snapshot(engine, exemptions={}, name_exemptions={})
    tenant = default_tenant(engine)
    with engine.begin() as conn:
        for key, day in (("b", 2), ("a", 2), ("c", 1)):
            conn.execute(
                sa.text("INSERT INTO hosts (host_id, name, added_at, tenant_id) VALUES (:id, :id, :at, :t)"),
                {"id": key, "at": datetime(2026, 12, day, tzinfo=UTC), "t": tenant},
            )
    runner.upgrade(_REVISION)
    connections = hub_store_connections(engine)
    hosts = HostRegistryStore(connections)
    service = HostOrderService(hosts, HubTransactions(connections))
    assert [h.host_id for h in hosts.list_hosts()] == ["c", "a", "b"]
    service.move("b", before=None, after=None)
    with engine.begin() as conn:
        conn.execute(sa.text("UPDATE alembic_version SET version_num = :parent"), {"parent": _PARENT})
    runner.upgrade(_REVISION)
    assert [h.host_id for h in hosts.list_hosts()] == ["b", "c", "a"]
    runner.downgrade(_PARENT)
    assert schema_snapshot(engine, exemptions={}, name_exemptions={}) == before
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT host_id FROM hosts ORDER BY added_at, host_id")).scalars().all() == [
            "c",
            "a",
            "b",
        ]
