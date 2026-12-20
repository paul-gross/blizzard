"""``GET /chunks/{id}`` — the detail route's graph-name priming (component tier).

Proves the route primes every graph id its history/restarts/migrations/intended
migration name, so it never reifies a whole graph except the one conditional read
the pending poll still needs for a node's poll policy."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest

from tests.support.scaffolding import (
    build_hub,
    hub_store_connections,
    ingest,
    rebuilt_default_service,
    resolve_default_tenant_with,
)
from winter_fleet.hub.api.chunk_detail import ChunkDetailLoader
from winter_fleet.hub.domain.graph.model import Graph, IReadGraphRepository
from winter_fleet.hub.domain.kernel.transactions import ReadTransaction
from winter_fleet.hub.store.internal.graph_store import GraphStore
from winter_fleet.hub.store.scoped import ScopedConnections


class _CountingGraphStore(GraphStore):
    """Counts calls to the fully-reifying reads, `get` and `get_many`, so a test can pin that the detail
    route reaches them only through the pending poll's own conditional path."""

    def __init__(self, store: ScopedConnections) -> None:
        super().__init__(store)
        self.get_calls = 0

    def get(self, graph_id: str) -> Graph | None:
        self.get_calls += 1
        return super().get(graph_id)

    def get_many(self, graph_ids: Sequence[str], *, transaction: ReadTransaction | None = None) -> dict[str, Graph]:
        self.get_calls += 1
        return super().get_many(graph_ids, transaction=transaction)


def test_chunk_detail_never_reifies_a_graph_with_no_pending_poll(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = build_hub(tmp_path)
    chunk_id = ingest(hub, [{"source": "default", "ref": "1"}])

    counting_graphs = _CountingGraphStore(hub_store_connections(hub.engine))
    assert hub.app is not None
    loader = rebuilt_default_service(hub, ChunkDetailLoader, graphs=counting_graphs)
    resolve_default_tenant_with(hub, monkeypatch, {ChunkDetailLoader: loader, IReadGraphRepository: counting_graphs})

    resp = hub.client.get(f"/api/chunks/{chunk_id}")

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["pending"] is None
    assert body["graph_name"] is not None
    assert body["current_node_name"] is not None
    assert counting_graphs.get_calls == 0
