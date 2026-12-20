"""The reason revision preserves historical transitions across both directions."""

from datetime import UTC, datetime

import pytest
import sqlalchemy as sa

from tests.support.migrations.store_backends import MigratedHub
from tests.support.migrations.store_migrations import schema_snapshot
from tests.support.scaffolding import seed_graph, stamp
from winter_fleet.hub.store import schema as s

pytestmark = pytest.mark.component

_PARENT = "20261116_0900_egress_order"
_REVISION = "20261117_0900_transition_reason"
_AT = datetime(2026, 11, 1, tzinfo=UTC)
_COLUMNS = (
    "transition_id, chunk_id, graph_id, from_node_id, to_node_id, choice_name, "
    "decision_id, epoch, runner_id, recorded_at, tenant_id"
)


def _rows(conn: sa.Connection) -> list[tuple[object, ...]]:
    return [tuple(row) for row in conn.execute(sa.text(f"SELECT {_COLUMNS} FROM transitions ORDER BY transition_id"))]


def test_interrupted_upgrade_resumes_before_revision_stamp(
    migrated_hub: MigratedHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, engine = migrated_hub(_PARENT)
    from alembic.operations import Operations

    add_column = Operations.add_column

    def interrupt_after_add(self: Operations, table_name: str, column: sa.Column[object]) -> None:
        add_column(self, table_name, column)
        raise RuntimeError("interrupted after adding column")

    with monkeypatch.context() as patch:
        patch.setattr(Operations, "add_column", interrupt_after_add)
        with pytest.raises(RuntimeError, match="interrupted after adding column"):
            runner.upgrade(_REVISION)

    assert ("reason" in {col["name"] for col in sa.inspect(engine).get_columns("transitions")}) == (
        engine.dialect.name == "sqlite"
    )
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT version_num FROM alembic_version")).scalar_one() == _PARENT

    runner.upgrade(_REVISION)
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT version_num FROM alembic_version")).scalar_one() == _REVISION
    assert [col["name"] for col in sa.inspect(engine).get_columns("transitions")].count("reason") == 1


def test_populated_parent_upgrade_downgrade_upgrade(migrated_hub: MigratedHub) -> None:
    runner, engine = migrated_hub(_PARENT)
    before = schema_snapshot(engine, exemptions={}, name_exemptions={})
    assert "reason" not in {col["name"] for col in sa.inspect(engine).get_columns("transitions")}
    with engine.begin() as conn:
        seed_graph(conn, "gr_1", at=_AT)
        conn.execute(sa.insert(s.chunks).values(stamp(s.chunks, chunk_id="ch_1", graph_id="gr_1", minted_at=_AT)))
        transitions = sa.Table("transitions", sa.MetaData(), autoload_with=conn)
        for transition_id, node, choice in (("tr_1", "review", "success"), ("tr_2", "done", "approve")):
            conn.execute(
                sa.insert(transitions).values(
                    stamp(
                        s.transitions,
                        transition_id=transition_id,
                        chunk_id="ch_1",
                        graph_id="gr_1",
                        from_node_id="build",
                        to_node_id=node,
                        choice_name=choice,
                        epoch=1,
                        runner_id="runner",
                        recorded_at=_AT,
                    )
                )
            )
        original = _rows(conn)

    runner.upgrade(_REVISION)
    columns = {col["name"]: col for col in sa.inspect(engine).get_columns("transitions")}
    assert columns["reason"]["nullable"] is True
    with engine.begin() as conn:
        assert _rows(conn) == original
        assert conn.execute(sa.text("SELECT reason FROM transitions ORDER BY transition_id")).scalars().all() == [
            None,
            None,
        ]
        conn.execute(sa.text("UPDATE transitions SET reason='approved' WHERE transition_id='tr_2'"))

    runner.downgrade(_PARENT)
    assert schema_snapshot(engine, exemptions={}, name_exemptions={}) == before
    with engine.connect() as conn:
        assert _rows(conn) == original

    runner.upgrade(_REVISION)
    with engine.connect() as conn:
        assert _rows(conn) == original
        assert conn.execute(sa.text("SELECT reason FROM transitions ORDER BY transition_id")).scalars().all() == [
            None,
            None,
        ]
