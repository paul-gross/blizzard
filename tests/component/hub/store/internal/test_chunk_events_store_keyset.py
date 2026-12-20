"""``list_events``' keyset read pages ties on ``recorded_at`` identically on every store backend."""

from __future__ import annotations

from datetime import timedelta

from tests.support.migrations.event_log import T0
from tests.support.migrations.store_backends import Backend, MigratedHub
from tests.support.scaffolding import chunk_stores, seed_chunk, seed_graph
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.event_log import EventLogSeverity
from winter_fleet.hub.domain.chunk.model import EventPosition, OperationalEvent


def test_instant_ties_page_once_each_newest_first(migrated_hub: MigratedHub, store_backend: Backend) -> None:
    _, engine = migrated_hub("head")
    with engine.begin() as conn:
        seed_graph(conn, "gr_1", at=T0)
        seed_chunk(conn, "ch_a", graph_id="gr_1", at=T0)
    store = chunk_stores(engine, FixedClock(T0))
    for n in range(12):
        store.events.record_event(
            severity=EventLogSeverity.WARNING,
            kind="worker-lost" if n % 3 == 0 else "attempt-failed",
            runner_id="r1",
            chunk_id="ch_a",
            lease_id=None,
            node_name=None,
            message=f"m{n}",
            detail=None,
            at=T0 + timedelta(seconds=n // 4),
        )

    def walk(kind: str | None = None) -> list[OperationalEvent]:
        walked: list[OperationalEvent] = []
        before: EventPosition | None = None
        while True:
            page = store.events.list_events(before=before, limit=5, kind=kind)
            walked += page
            if len(page) < 5:
                return walked
            before = EventPosition(page[-1].recorded_at, page[-1].id)

    assert [e.message for e in walk()] == [f"m{n}" for n in reversed(range(12))]
    assert [e.message for e in walk("worker-lost")] == ["m9", "m6", "m3", "m0"]
