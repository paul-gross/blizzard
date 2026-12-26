"""A downgrade restores the schema before named leases."""

from __future__ import annotations

import pytest
import sqlalchemy as sa

from tests.support.migrations.store_backends import MigratedHub
from tests.support.migrations.store_migrations import schema_snapshot

pytestmark = [pytest.mark.component]

_PARENT = "20261225_1000_host_order"
_REVISION = "20261226_0900_named_leases"


def test_named_leases_round_trip(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    before = schema_snapshot(engine, exemptions={}, name_exemptions={})
    runner.upgrade(_REVISION)
    assert sa.inspect(engine).get_pk_constraint("named_leases")["constrained_columns"] == ["tenant_id", "name"]
    runner.downgrade(_PARENT)
    assert schema_snapshot(engine, exemptions={}, name_exemptions={}) == before
