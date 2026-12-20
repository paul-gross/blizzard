"""``bzh:live-set-read`` — an urgency's open count settles in the store query (component tier).

A chunk with no terminal transition is counted in SQL without loading its facts; only a chunk that has one is loaded
and derived. The counts equal the full derivation's non-terminal chunks per urgency across every terminal path."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, insert

from tests.support.scaffolding import (
    HubHarness,
    build_hub,
    chunk_stores,
    hub_store_connections,
    seed_chunk_record,
    seed_graph,
    seed_promote,
    stamp,
)
from winter_fleet.foundation.chunk_status import TERMINAL_STATUSES
from winter_fleet.hub.domain.chunk.model import Chunk
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.graph.model import RESERVED_TERMINAL
from winter_fleet.hub.domain.urgency.model import UrgencyId
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal import urgency_chunks_store
from winter_fleet.hub.store.internal.urgency_chunks_store import UrgencyChunksStore

_T0 = datetime(2026, 1, 1, tzinfo=UTC)
_URGENT, _OTHER = UrgencyId("urg_a"), UrgencyId("urg_b")


def _at(seconds: int) -> datetime:
    return _T0 + timedelta(seconds=seconds)


def _mint(hub: HubHarness, chunk_id: str, urgency: UrgencyId = _URGENT) -> None:
    stores = chunk_stores(hub.engine, hub.clock)
    seed_chunk_record(stores, Chunk(chunk_id=chunk_id, graph_id="gr_1", work_refs=[], minted_at=_T0, default_model=[]))
    seed_promote(stores, hub.engine, chunk_id, at=_T0)
    store = hub_store_connections(hub.engine)
    with store.write("carry_urgency") as conn:
        conn.execute(store.update(s.chunks).where(s.chunks.c.chunk_id == chunk_id).values(urgency_id=urgency))


def _transition(engine: Engine, chunk_id: str, to_node: str, *, epoch: int, at: int) -> None:
    with engine.begin() as conn:
        conn.execute(
            insert(s.transitions).values(
                stamp(
                    s.transitions,
                    transition_id=f"tr_{chunk_id}_{epoch}_{to_node}",
                    chunk_id=chunk_id,
                    graph_id="gr_1",
                    from_node_id=None,
                    to_node_id=to_node,
                    epoch=epoch,
                    runner_id="r",
                    recorded_at=_at(at),
                )
            )
        )


def _fact(engine: Engine, table: Any, **values: Any) -> None:
    with engine.begin() as conn:
        conn.execute(insert(table).values(stamp(table, **values)))


def _hub(tmp_path: Path) -> HubHarness:
    hub = build_hub(tmp_path)
    with hub.engine.begin() as conn:
        seed_graph(conn, "gr_1", at=_T0)
    for index in range(2):
        _mint(hub, f"ch_open_{index}")
    _mint(hub, "ch_other_open", _OTHER)
    _mint(hub, "ch_stopped")
    _fact(hub.engine, s.chunk_stopped, chunk_id="ch_stopped", stopped_at=_at(5))
    _mint(hub, "ch_completed")
    _fact(hub.engine, s.chunk_completed, chunk_id="ch_completed", completed_at=_at(5), completed_by="op")
    _mint(hub, "ch_stop_tied_completion")
    _fact(hub.engine, s.chunk_stopped, chunk_id="ch_stop_tied_completion", stopped_at=_at(5))
    _fact(hub.engine, s.chunk_completed, chunk_id="ch_stop_tied_completion", completed_at=_at(5), completed_by="op")
    _mint(hub, "ch_done_by_transition")
    _transition(hub.engine, "ch_done_by_transition", RESERVED_TERMINAL, epoch=1, at=5)
    _mint(hub, "ch_requeued")  # a terminal transition a later movement superseded: open, in the residue
    _transition(hub.engine, "ch_requeued", RESERVED_TERMINAL, epoch=1, at=5)
    _transition(hub.engine, "ch_requeued", "nd_2", epoch=2, at=6)
    _mint(hub, "ch_tied")  # an exact tie with a later movement: the derivation settles it
    _transition(hub.engine, "ch_tied", RESERVED_TERMINAL, epoch=1, at=5)
    _transition(hub.engine, "ch_tied", "nd_2", epoch=1, at=5)
    _mint(hub, "ch_grouped")
    _fact(hub.engine, s.chunk_grouped, chunk_id="ch_grouped", grouped_into="ch_open_0", grouped_at=_at(5))
    _mint(hub, "ch_deleted")
    _fact(hub.engine, s.chunk_deleted, chunk_id="ch_deleted", deleted_at=_at(5), deleted_by="op")
    return hub


def _derived(hub: HubHarness) -> dict[UrgencyId, int]:
    facts = hub.default_adapter(IReadChunkFactsRepository).load_all_facts()
    counts = {_URGENT: 0, _OTHER: 0}
    store = hub_store_connections(hub.engine)
    with store.read("carried") as conn:
        carried = dict(conn.execute(store.select(s.chunks, s.chunks.c.chunk_id, s.chunks.c.urgency_id)).tuples().all())
    for chunk_id, held in facts.items():
        if held.status() not in TERMINAL_STATUSES:
            counts[UrgencyId(carried[chunk_id])] += 1
    return counts


def test_open_counts_equal_the_full_derivation_across_every_terminal_path(tmp_path: Path) -> None:
    hub = _hub(tmp_path)
    held = UrgencyChunksStore(hub_store_connections(hub.engine))

    counted = held.open_counts([_URGENT, _OTHER, UrgencyId("urg_none")])

    assert counted == {**_derived(hub), UrgencyId("urg_none"): 0}
    assert counted[_URGENT] == 3  # two open, and the requeued one
    assert held.open_chunks(_URGENT) == ["ch_open_0", "ch_open_1", "ch_requeued"]


def test_an_open_chunk_with_no_terminal_transition_never_reaches_a_fact_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = _hub(tmp_path)
    loaded: list[str] = []
    load = urgency_chunks_store.load_chunk_facts

    def recording(conn: Any, chunk_ids: Any, **kwargs: Any) -> Any:
        loaded.extend(chunk_ids)
        return load(conn, chunk_ids, **kwargs)

    monkeypatch.setattr(urgency_chunks_store, "load_chunk_facts", recording)

    UrgencyChunksStore(hub_store_connections(hub.engine)).open_counts([_URGENT, _OTHER])

    assert sorted(loaded) == ["ch_requeued", "ch_tied"]
