"""A forge row written before the rate reserve keeps its fields and reads null in the new columns."""

from datetime import UTC, datetime

import pytest
import sqlalchemy as sa

from tests.support.migrations.store_backends import MigratedHub
from tests.support.scaffolding import default_tenant, stamp
from winter_fleet.hub.store import schema as s

pytestmark = pytest.mark.component
_PARENT = "20261213_0900_no_ci_grace"
_REVISION = "20261213_1000"
_COLUMNS = {"rate_reserve_watching_pct", "rate_reserve_sweeping_pct"}


def test_forge_rate_reserve_upgrade_and_downgrade(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    tenant = default_tenant(engine)
    now = datetime(2026, 12, 13, tzinfo=UTC)
    table = s.forges
    with engine.begin() as conn:
        conn.execute(
            table.insert().values(
                stamp(
                    table,
                    forge_id="frg_ghe",
                    slug="ghe",
                    name="GHE",
                    kind="github",
                    api_base="https://ghe.example/api/v3",
                    web_base=None,
                    revision=3,
                    created_at=now,
                    created_by="operator",
                )
            )
        )
    runner.upgrade(_REVISION)
    with engine.connect() as conn:
        query = sa.select(
            table.c.slug, table.c.revision, table.c.rate_reserve_watching_pct, table.c.rate_reserve_sweeping_pct
        ).where(table.c.tenant_id == tenant)
        assert conn.execute(query).one() == ("ghe", 3, None, None)
    runner.downgrade(_PARENT)
    with engine.connect() as conn:
        assert _COLUMNS.isdisjoint(c["name"] for c in sa.inspect(conn).get_columns(table.name))
        assert conn.scalar(sa.select(table.c.slug).where(table.c.tenant_id == tenant)) == "ghe"
