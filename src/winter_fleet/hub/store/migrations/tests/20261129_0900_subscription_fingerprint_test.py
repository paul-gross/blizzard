"""The fingerprint revision adds a nullable column to both usage tables and preserves their rows both ways."""

from datetime import UTC, datetime

import pytest
import sqlalchemy as sa

from tests.support.migrations.store_backends import MigratedHub
from tests.support.migrations.store_migrations import schema_snapshot
from tests.support.scaffolding import stamp
from winter_fleet.hub.store import schema as s

pytestmark = pytest.mark.component

_PARENT = "20261117_0900_transition_reason"
_REVISION = "20261129_0900_subscription_fingerprint"
_AT = datetime(2026, 11, 1, tzinfo=UTC)
_TABLES = {"host_external_usage": "host_id", "runner_external_usage": "runner_id"}
_COLUMNS = "slug, name, sampled_at, windows, updated_at, tenant_id"


def _columns(engine: sa.Engine, table: str) -> dict[str, dict[str, object]]:
    return {col["name"]: dict(col) for col in sa.inspect(engine).get_columns(table)}


def _rows(conn: sa.Connection) -> dict[str, list[tuple[object, ...]]]:
    return {
        table: [tuple(row) for row in conn.execute(sa.text(f"SELECT {owner}, {_COLUMNS} FROM {table} ORDER BY slug"))]
        for table, owner in _TABLES.items()
    }


def _fingerprints(conn: sa.Connection) -> dict[str, list[object]]:
    return {
        table: list(conn.execute(sa.text(f"SELECT fingerprint FROM {table} ORDER BY slug")).scalars())
        for table in _TABLES
    }


def test_interrupted_upgrade_resumes_before_revision_stamp(
    migrated_hub: MigratedHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, engine = migrated_hub(_PARENT)
    from alembic.operations import Operations

    add_column = Operations.add_column

    def interrupt_after_first_add(self: Operations, table_name: str, column: sa.Column[object]) -> None:
        add_column(self, table_name, column)
        raise RuntimeError("interrupted after adding column")

    with monkeypatch.context() as patch:
        patch.setattr(Operations, "add_column", interrupt_after_first_add)
        with pytest.raises(RuntimeError, match="interrupted after adding column"):
            runner.upgrade(_REVISION)

    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT version_num FROM alembic_version")).scalar_one() == _PARENT
    assert ("fingerprint" in _columns(engine, "host_external_usage")) == (engine.dialect.name == "sqlite")
    assert "fingerprint" not in _columns(engine, "runner_external_usage")

    runner.upgrade(_REVISION)
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT version_num FROM alembic_version")).scalar_one() == _REVISION
    for table in _TABLES:
        assert [col["name"] for col in sa.inspect(engine).get_columns(table)].count("fingerprint") == 1


def test_populated_parent_upgrade_downgrade_upgrade(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    before = schema_snapshot(engine, exemptions={}, name_exemptions={})
    with engine.begin() as conn:
        for table, owner in _TABLES.items():
            reflected = sa.Table(table, sa.MetaData(), autoload_with=conn)
            assert "fingerprint" not in reflected.c
            for slug in ("anthropic", "openai"):
                conn.execute(
                    sa.insert(reflected).values(
                        stamp(
                            getattr(s, table),
                            **{owner: "owner_1"},
                            slug=slug,
                            name=slug.title(),
                            sampled_at=_AT,
                            windows="[]",
                            updated_at=_AT,
                        )
                    )
                )
        original = _rows(conn)

    runner.upgrade(_REVISION)
    for table in _TABLES:
        assert _columns(engine, table)["fingerprint"]["nullable"] is True
    with engine.begin() as conn:
        assert _rows(conn) == original
        assert _fingerprints(conn) == {table: [None, None] for table in _TABLES}
        for table in _TABLES:
            conn.execute(sa.text(f"UPDATE {table} SET fingerprint='{'a' * 64}' WHERE slug='openai'"))

    runner.downgrade(_PARENT)
    assert schema_snapshot(engine, exemptions={}, name_exemptions={}) == before
    with engine.connect() as conn:
        assert _rows(conn) == original

    runner.upgrade(_REVISION)
    with engine.connect() as conn:
        assert _rows(conn) == original
        assert _fingerprints(conn) == {table: [None, None] for table in _TABLES}
