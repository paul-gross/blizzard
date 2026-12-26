"""``GET /api/queue`` and ``GET /api/backlog`` — the ordered-list read paths (component
tier).

Proves each peek derives the whole fleet's statuses, and each entry's blocked marking,
with bulk reads only, so its query count is unchanged as the fleet grows and never
reaches per-chunk ``load_facts`` at all."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from tests.support.acts import RecordedActs
from tests.support.scaffolding import (
    HubHarness,
    build_hub,
    capture_statements,
    count_queries,
    count_rows_read,
    hub_store_connections,
    ingest,
    rebuilt_default_service,
    resolve_default_tenant_with,
)
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.clock import IClock
from winter_fleet.hub.api.queue import QueueViewAssembler
from winter_fleet.hub.domain.chunk.model import ChunkFacts
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.queue import IReadChunkQueueRepository, IWriteChunkQueueRepository
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.kernel.transactions import Transaction
from winter_fleet.hub.domain.operations.queue import QueueOrder, QueueService
from winter_fleet.hub.store.internal.chunk_facts_store import ChunkFactsStore
from winter_fleet.hub.store.internal.chunk_record_store import ChunkRecordStore
from winter_fleet.hub.store.internal.urgency_store import UrgencyOrderStore
from winter_fleet.hub.store.scoped import ScopedConnections
from winter_fleet.hub.store.transactions import HubTransactions

_PEEKS = [("/api/queue", True), ("/api/backlog", False)]


def _seed(hub: HubHarness, n: int, *, promote: bool) -> None:
    for i in range(n):
        ingest(hub, [{"source": "default", "ref": str(i)}], promote=promote)


@pytest.mark.parametrize(("path", "promote"), _PEEKS)
def test_peek_query_count_is_independent_of_fleet_size(tmp_path: Path, path: str, promote: bool) -> None:
    (tmp_path / "small").mkdir()
    (tmp_path / "large").mkdir()
    small = build_hub(tmp_path / "small")
    _seed(small, 3, promote=promote)
    large = build_hub(tmp_path / "large")
    _seed(large, 9, promote=promote)  # 3x the small fleet

    results: dict[str, int] = {}

    def call(hub: HubHarness, key: str) -> None:
        resp = hub.client.get(path)
        assert resp.status_code == 200, resp.text
        results[key] = len(resp.json()["entries"])

    small_count = count_queries(small.engine, lambda: call(small, "small"))
    large_count = count_queries(large.engine, lambda: call(large, "large"))

    assert results == {"small": 3, "large": 9}
    assert small_count == large_count


@pytest.mark.parametrize(("path", "promote"), _PEEKS)
@pytest.mark.parametrize("fleet_size", [7, 25])
def test_page_marks_only_its_dependents_but_resolves_off_page_prerequisites(
    tmp_path: Path, path: str, promote: bool, fleet_size: int
) -> None:
    hub = build_hub(tmp_path)
    prerequisite = ingest(hub, [{"source": "default", "ref": "prerequisite"}], promote=promote)
    dependents = [ingest(hub, [{"source": "default", "ref": str(i)}], promote=promote) for i in range(fleet_size)]
    for dependent in dependents:
        assert (
            hub.client.post(
                f"/api/chunks/{dependent}/dependencies", json={"prerequisite_chunk_id": prerequisite}
            ).status_code
            == 202
        )

    # The second page must name a dependent; otherwise an equal-rank prerequisite
    # can land there and correctly have no blocked marking.
    positioned = hub.client.post(f"{path}/position", json={"chunk_id": prerequisite, "after_chunk_id": None})
    assert positioned.status_code == 200, positioned.text
    page = hub.client.get(path, params={"limit": 1})
    assert page.status_code == 200, page.text
    assert page.json()["entries"][0]["chunk_id"] == prerequisite
    with capture_statements(hub.engine) as statements:
        page = hub.client.get(path, params={"limit": 1, "cursor": page.json()["next_cursor"]})
    assert page.status_code == 200, page.text
    entry = page.json()["entries"][0]
    assert entry["blocked"] == {"prerequisite_chunk_id": prerequisite, "unmet_count": 1}
    edge_reads = [(sql, params) for sql, params in statements if "FROM chunk_dependencies" in sql]
    assert len(edge_reads) == 1
    assert dependents.count(entry["chunk_id"]) == 1
    assert sum(dependent in str(edge_reads[0][1]) for dependent in dependents) == 1

    detail = hub.client.get(f"/api/chunks/{entry['chunk_id']}")
    assert detail.json()["blocked"] == entry["blocked"]
    reordered = hub.client.put(path, json={"chunk_ids": [entry["chunk_id"]]})
    assert reordered.status_code == 200, reordered.text
    assert any(row["blocked"] == entry["blocked"] for row in reordered.json()["entries"])


class _CountingFactsStore(ChunkFactsStore):
    """Counts the bulk and per-chunk facts seams, so a test can pin which shape a peek
    actually reaches."""

    def __init__(self, store: ScopedConnections, clock: IClock) -> None:
        super().__init__(store, clock)
        self.load_all_facts_calls = 0
        self.load_live_statuses_calls = 0
        self.load_facts_calls = 0

    def load_all_facts(self) -> dict[str, ChunkFacts]:
        self.load_all_facts_calls += 1
        return super().load_all_facts()

    def load_live_statuses(self, *, transaction: Transaction | None = None) -> dict[str, ChunkStatus]:
        self.load_live_statuses_calls += 1
        return super().load_live_statuses(transaction=transaction)

    def load_facts(self, chunk_id: str, *, transaction: Transaction | None = None) -> ChunkFacts | None:
        self.load_facts_calls += 1
        return super().load_facts(chunk_id, transaction=transaction)


def _wire_counting_facts(hub: HubHarness, monkeypatch: pytest.MonkeyPatch) -> _CountingFactsStore:
    """Swap the hub's facts seam for a counting one: the route's facts key, the queue view assembler and the queue
    service all get the same instance."""
    counting = _CountingFactsStore(hub_store_connections(hub.engine), hub.clock)
    record = ChunkRecordStore(hub_store_connections(hub.engine), hub.clock)
    assert hub.app is not None
    order = QueueOrder(
        queue=hub.default_adapter(IReadChunkQueueRepository),
        record=record,
        urgency_order=UrgencyOrderStore(hub_store_connections(hub.engine)),
    )
    service = QueueService(
        queue=hub.default_adapter(IWriteChunkQueueRepository),
        facts=counting,
        transactions=HubTransactions(hub_store_connections(hub.engine)),
        clock=hub.clock,
        order=order,
        acts=RecordedActs(),
    )
    queues = rebuilt_default_service(hub, QueueViewAssembler, facts=counting, order=order)
    resolve_default_tenant_with(
        hub,
        monkeypatch,
        {
            QueueViewAssembler: queues,
            IReadChunkFactsRepository: counting,
            IReadChunkRecordRepository: record,
            QueueOrder: order,
            QueueService: service,
        },
    )
    return counting


@pytest.mark.parametrize(("path", "promote"), _PEEKS)
def test_peek_reads_statuses_in_bulk_once_and_never_per_chunk(
    tmp_path: Path, path: str, promote: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = build_hub(tmp_path)
    ingest(hub, [{"source": "default", "ref": "1"}], promote=promote)
    ingest(hub, [{"source": "default", "ref": "2"}], promote=promote)

    counting = _wire_counting_facts(hub, monkeypatch)

    resp = hub.client.get(path)

    assert resp.status_code == 200, resp.text
    assert len(resp.json()["entries"]) == 2
    # The whole request — ordering, candidate filtering, and blocked marking alike —
    # derives the fleet's statuses exactly once, and never falls back to `load_all_facts`
    # or a per-chunk `load_facts`.
    assert counting.load_live_statuses_calls == 1
    assert counting.load_all_facts_calls == 0
    assert counting.load_facts_calls == 0


@pytest.mark.parametrize("path", ["/api/queue", "/api/backlog"])
def test_replace_issues_one_load_live_statuses_call_on_success(
    tmp_path: Path, path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    promote = path == "/api/queue"
    hub = build_hub(tmp_path)
    a = ingest(hub, [{"source": "default", "ref": "1"}], promote=promote)
    b = ingest(hub, [{"source": "default", "ref": "2"}], promote=promote)

    counting = _wire_counting_facts(hub, monkeypatch)

    resp = hub.client.put(path, json={"chunk_ids": [b, a]})

    assert resp.status_code == 200, resp.text
    # The unit's one derivation decides the order the write lands on and decorates the response.
    assert counting.load_live_statuses_calls == 1
    assert counting.load_all_facts_calls == 0


@pytest.mark.parametrize("path", ["/api/queue", "/api/backlog"])
def test_replace_issues_one_load_live_statuses_call_on_conflict(
    tmp_path: Path, path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    promote = path == "/api/queue"
    hub = build_hub(tmp_path)
    ingest(hub, [{"source": "default", "ref": "1"}], promote=promote)
    elsewhere = ingest(hub, [{"source": "default", "ref": "2"}], promote=not promote)

    counting = _wire_counting_facts(hub, monkeypatch)

    resp = hub.client.put(path, json={"chunk_ids": [elsewhere]})

    assert resp.status_code == 409, resp.text
    # The unit's one derivation finds the named chunk in the other list.
    assert counting.load_live_statuses_calls == 1
    assert counting.load_all_facts_calls == 0


@pytest.mark.parametrize("path", ["/api/queue/position", "/api/backlog/position"])
def test_reposition_issues_one_load_live_statuses_call_on_success(
    tmp_path: Path, path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    promote = path == "/api/queue/position"
    hub = build_hub(tmp_path)
    a = ingest(hub, [{"source": "default", "ref": "1"}], promote=promote)
    b = ingest(hub, [{"source": "default", "ref": "2"}], promote=promote)

    counting = _wire_counting_facts(hub, monkeypatch)

    resp = hub.client.post(path, json={"chunk_id": b, "after_chunk_id": None if a == b else a})

    assert resp.status_code == 200, resp.text
    # The unit's one derivation decides the slot the write lands on and decorates the response.
    assert counting.load_live_statuses_calls == 1
    assert counting.load_all_facts_calls == 0


@pytest.mark.parametrize("path", ["/api/queue/position", "/api/backlog/position"])
def test_reposition_issues_one_load_live_statuses_call_on_conflict(
    tmp_path: Path, path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    promote = path == "/api/queue/position"
    hub = build_hub(tmp_path)
    ingest(hub, [{"source": "default", "ref": "1"}], promote=promote)
    elsewhere = ingest(hub, [{"source": "default", "ref": "2"}], promote=not promote)

    counting = _wire_counting_facts(hub, monkeypatch)

    resp = hub.client.post(path, json={"chunk_id": elsewhere, "after_chunk_id": None})

    assert resp.status_code == 409, resp.text
    # The unit's one derivation finds the named chunk in the other list.
    assert counting.load_live_statuses_calls == 1
    assert counting.load_all_facts_calls == 0


@pytest.mark.parametrize("path", ["/api/queue", "/api/backlog"])
def test_an_unknown_id_is_refused_without_deriving_statuses(
    tmp_path: Path, path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = build_hub(tmp_path)
    counting = _wire_counting_facts(hub, monkeypatch)

    replaced = hub.client.put(path, json={"chunk_ids": ["ch_no_such_chunk"]})
    moved = hub.client.post(f"{path}/position", json={"chunk_id": "ch_no_such_chunk", "after_chunk_id": None})

    assert replaced.status_code == 409, replaced.text
    assert moved.status_code == 409, moved.text
    assert counting.load_live_statuses_calls == 0


@pytest.mark.parametrize(("path", "promote"), _PEEKS)
def test_whole_order_replace_writes_every_position_in_one_transaction_regardless_of_length(
    tmp_path: Path, path: str, promote: bool
) -> None:
    """A whole-order replace over N chunks costs one write transaction, not N — the
    statement count must not grow with the queue's length. Each names only the list's last
    chunk, so the row locks the replace declares stay the same while every position is rewritten."""
    replace_path = "/api/queue" if path == "/api/queue" else "/api/backlog"
    (tmp_path / "small").mkdir()
    (tmp_path / "large").mkdir()
    small = build_hub(tmp_path / "small")
    large = build_hub(tmp_path / "large")

    def minted(hub: HubHarness, count: int) -> list[str]:
        """``count`` chunks an instant apart, so the last is last in the list and moving it is a change."""
        ids: list[str] = []
        for i in range(count):
            ids.append(ingest(hub, [{"source": "default", "ref": str(i)}], promote=promote))
            hub.clock.advance(timedelta(seconds=1))
        return ids

    small_ids = minted(small, 3)
    large_ids = minted(large, 9)

    def call(hub: HubHarness, ids: list[str]) -> None:
        resp = hub.client.put(replace_path, json={"chunk_ids": [ids[-1]]})
        assert resp.status_code == 200, resp.text

    small_count = count_queries(small.engine, lambda: call(small, small_ids))
    large_count = count_queries(large.engine, lambda: call(large, large_ids))

    assert small_count == large_count


@pytest.mark.parametrize(("path", "promote"), _PEEKS)
def test_page_statement_count_is_independent_of_fleet_size_at_a_fixed_limit(
    tmp_path: Path, path: str, promote: bool
) -> None:
    counts: dict[int, int] = {}
    for fleet_size in (3, 12):
        (tmp_path / str(fleet_size)).mkdir()
        hub = build_hub(tmp_path / str(fleet_size))
        _seed(hub, fleet_size, promote=promote)

        def call(hub: HubHarness = hub) -> None:
            resp = hub.client.get(path, params={"limit": 2})
            assert resp.status_code == 200, resp.text
            assert len(resp.json()["entries"]) == 2

        counts[fleet_size] = count_queries(hub.engine, call)

    assert counts[3] == counts[12]


def _seed_ordered(tmp_path: Path, path: str, promote: bool, *, off_page_refs: int) -> tuple[HubHarness, list[str]]:
    """Five chunks in a fixed list order; the three past a two-long page hold ``off_page_refs`` work refs each."""
    tmp_path.mkdir()
    hub = build_hub(tmp_path)
    ids = [
        ingest(
            hub,
            [{"source": "default", "ref": f"{i}-{j}"} for j in range(1 if i < 2 else off_page_refs)],
            promote=promote,
        )
        for i in range(5)
    ]
    # Reversed first: a reorder to the order already standing writes no position.
    for order in (ids[::-1], ids):
        assert hub.client.put(path, json={"chunk_ids": order}).status_code == 200
    return hub, ids


@pytest.mark.parametrize(("path", "promote"), _PEEKS)
def test_page_reconstitutes_only_its_own_chunks(tmp_path: Path, path: str, promote: bool) -> None:
    rows: dict[int, int] = {}
    for off_page_refs in (1, 6):
        hub, ids = _seed_ordered(tmp_path / str(off_page_refs), path, promote, off_page_refs=off_page_refs)

        def call(hub: HubHarness = hub, ids: list[str] = ids) -> None:
            resp = hub.client.get(path, params={"limit": 2})
            assert resp.status_code == 200, resp.text
            assert [e["chunk_id"] for e in resp.json()["entries"]] == ids[:2]

        rows[off_page_refs] = count_rows_read(hub.engine, call)
        with capture_statements(hub.engine) as statements:
            call()
        reconstituting = [
            parameters
            for sql, parameters in statements
            if "FROM chunk_work_refs" in sql or "chunks.default_model" in sql
        ]
        assert len(reconstituting) == 2
        for parameters in reconstituting:
            assert {p for p in parameters if p in ids} == set(ids[:2])

    assert rows[1] == rows[6]


_RENDERINGS = [
    ("GET", "/api/fleet/queue/peek", True),
    ("PUT", "/api/queue", True),
    ("POST", "/api/queue/position", True),
    ("PUT", "/api/backlog", False),
    ("POST", "/api/backlog/position", False),
]


@pytest.mark.parametrize(("method", "path", "ready"), _RENDERINGS)
def test_whole_list_renderings_read_edges_only_for_the_chunks_they_render(
    tmp_path: Path, method: str, path: str, ready: bool
) -> None:
    rows: dict[bool, int] = {}
    for off_list_edges in (False, True):
        (tmp_path / str(off_list_edges)).mkdir()
        hub = build_hub(tmp_path / str(off_list_edges))
        prerequisite = ingest(hub, [{"source": "default", "ref": "prerequisite"}], promote=False)
        rendered = [ingest(hub, [{"source": "default", "ref": f"in-{i}"}], promote=ready) for i in range(2)]
        outside = [ingest(hub, [{"source": "default", "ref": f"out-{i}"}], promote=not ready) for i in range(2)]
        for dependent in [rendered[0], *(outside if off_list_edges else [])]:
            declared = hub.client.post(
                f"/api/chunks/{dependent}/dependencies", json={"prerequisite_chunk_id": prerequisite}
            )
            assert declared.status_code == 202, declared.text
        # Chunks minted together rank in no fixed order, and a reorder that changes nothing writes nothing: reverse the
        # list first, so standing the moved chunk last writes every member's position and each measured reorder writes.
        standing = [*([] if ready else [prerequisite]), *rendered]
        for order in (standing[::-1], standing):
            stood = hub.client.put("/api/queue" if ready else "/api/backlog", json={"chunk_ids": order})
            assert stood.status_code == 200, stood.text
        body = {
            "GET": None,
            "PUT": {"chunk_ids": [rendered[1]]},
            "POST": {"chunk_id": rendered[1], "after_chunk_id": None},
        }[method]

        def call(hub: HubHarness = hub, body: object = body, dependent: str = rendered[0]) -> None:
            resp = hub.client.request(method, path, json=body)
            assert resp.status_code == 200, resp.text
            marked = {e["chunk_id"]: e["blocked"] for e in resp.json()["entries"] if e["blocked"] is not None}
            assert marked.keys() == {dependent}
            assert marked[dependent]["unmet_count"] == 1

        rows[off_list_edges] = count_rows_read(hub.engine, call)

    assert rows[False] == rows[True]
