"""``WorkItemStore`` round-trips its own written instants (``bzh:utc-instants``).

``created_at``/``edited_at``/``closed_at`` must read back UTC-aware — impossible on a
plain ``DateTime`` column, since sqlite drops ``tzinfo`` on write. See
``tests/unit/hub/store/internal/test_runner_registry_store_utc.py`` for the sibling proof against ``RunnerRegistryStore``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from tests.support.scaffolding import hub_store_connections, migrated_hub_at, seed_graph, seed_work_item
from tests.support.work_item_units import close_item
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.foundation.work_items import WorkItemClosure
from winter_fleet.hub.domain.chunk.model import WorkItemAuthor
from winter_fleet.hub.store.internal.work_item_store import WorkItemStore
from winter_fleet.hub.store.scoped import ScopedConnections

_NOW = datetime(2026, 7, 16, 12, 0, 0, tzinfo=UTC)


def _connections(tmp_path: Path) -> ScopedConnections:
    db_url = f"sqlite:///{tmp_path / 'hub.db'}"
    migrated_hub_at(db_url)
    engine = create_engine_from_url(db_url)
    with engine.begin() as conn:
        seed_graph(conn, "gr_1", at=_NOW)
    return hub_store_connections(engine)


def test_create_round_trips_its_own_written_instant(tmp_path: Path) -> None:
    connections = _connections(tmp_path)
    store = WorkItemStore(connections)

    item = seed_work_item(
        connections,
        graph_id="gr_1",
        author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
        at=_NOW,
    )

    fetched = store.get("hub", item.ref)
    assert fetched is not None
    assert fetched.created_at == _NOW
    assert fetched.edited_at == _NOW
    assert fetched.created_at.tzinfo is not None
    assert fetched.edited_at.tzinfo is not None


def test_close_round_trips_a_later_instant(tmp_path: Path) -> None:
    connections = _connections(tmp_path)
    store = WorkItemStore(connections)
    item = seed_work_item(
        connections,
        graph_id="gr_1",
        author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
        at=_NOW,
    )
    later = datetime(2026, 7, 16, 12, 5, 0, tzinfo=UTC)

    close_item(store, "hub", item.ref, closure=WorkItemClosure.DELIVERED, at=later)

    fetched = store.get("hub", item.ref)
    assert fetched is not None
    assert fetched.closed_at == later
    assert fetched.closed_at is not None
    assert fetched.closed_at.tzinfo is not None
