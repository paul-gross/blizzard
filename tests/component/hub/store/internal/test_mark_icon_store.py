"""The mark-icon store (component tier): a held digest stays one row, and a lost race leaves the unit whole."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, event, func, select

from tests.support.scaffolding import capture_statements, hub_scoped, hub_store_connections, migrate_to
from winter_fleet.foundation.marks import Icon, IconMediaType, Mark
from winter_fleet.hub.domain.graph.model import Graph
from winter_fleet.hub.store.internal.graph_store import GraphStore
from winter_fleet.hub.store.internal.mark_icon_store import MarkIconStore
from winter_fleet.hub.store.schema import mark_icons
from winter_fleet.hub.store.transactions import HubTransactions

_ICON = Icon(IconMediaType.PNG, b"\x89PNG\r\n\x1a\n")
_T0 = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
def engine(tmp_path: Path) -> Engine:
    _, engine = migrate_to(tmp_path, "head")
    return engine


def _rows(engine: Engine) -> int:
    with engine.connect() as conn:
        return conn.execute(hub_scoped(select(func.count()).select_from(mark_icons))).scalar_one()


def _graph() -> Graph:
    return Graph("gr_1", "alpha", "nd_1", nodes=[], edges=[], created_at=_T0, mark=Mark(icon_digest=_ICON.digest))


def test_a_held_icon_reads_back_and_holding_it_again_changes_nothing(engine: Engine) -> None:
    store = MarkIconStore(hub_store_connections(engine))
    assert (store.holds(_ICON.digest), store.get(_ICON.digest)) == (False, None)

    store.hold(_ICON)
    store.hold(_ICON)

    assert (store.holds(_ICON.digest), store.get(_ICON.digest)) == (True, _ICON)
    assert _rows(engine) == 1


def test_asking_whether_an_icon_is_held_reads_no_bytes(engine: Engine) -> None:
    store = MarkIconStore(hub_store_connections(engine))
    store.hold(_ICON)
    with capture_statements(engine) as statements:
        assert store.holds(_ICON.digest)
    assert not [sql for sql, _ in statements if "mark_icons.data" in sql]


def test_a_digest_a_concurrent_write_took_first_leaves_the_rest_of_the_unit_to_commit(engine: Engine) -> None:
    connections = hub_store_connections(engine)
    raced: list[str] = []

    def win_first(_conn: object, cursor: Any, statement: str, parameters: Any, *_: object) -> None:
        if statement.startswith("INSERT INTO mark_icons") and not raced:
            raced.append(statement)
            cursor.execute(statement, parameters)

    event.listen(engine, "before_cursor_execute", win_first)
    with HubTransactions(connections).begin() as unit:
        GraphStore(connections).mint(_graph(), definition_yaml="", at=_T0, transaction=unit)
        MarkIconStore(connections).hold(_ICON, transaction=unit)

    assert raced
    assert GraphStore(connections).get("gr_1") is not None
