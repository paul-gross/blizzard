"""``bzh:live-set-read`` — the delivering read narrows to hub steps in the store query (component tier).

``delivering_chunk_ids`` equals the full derivation's ``delivering`` set across every way a chunk reaches or leaves a
hub node, and it loads facts only for chunks standing at one."""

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
    count_rows_read,
    seed_chunk_record,
    seed_graph,
    seed_promote,
    stamp,
)
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.hub.domain.chunk.model import Chunk
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.graph.model import RESERVED_TERMINAL
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal import chunk_facts_store

_T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _at(seconds: int) -> datetime:
    return _T0 + timedelta(seconds=seconds)


def _mint(hub: HubHarness, chunk_id: str) -> None:
    stores = chunk_stores(hub.engine, hub.clock)
    seed_chunk_record(stores, Chunk(chunk_id=chunk_id, graph_id="gr_1", work_refs=[], minted_at=_T0, default_model=[]))
    seed_promote(stores, hub.engine, chunk_id, at=_T0)


def _insert(engine: Engine, table: Any, **values: Any) -> None:
    with engine.begin() as conn:
        conn.execute(insert(table).values(stamp(table, **values)))


def _transition(engine: Engine, chunk_id: str, to_node: str, *, epoch: int, at: int) -> None:
    _insert(
        engine,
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


def _migrate(engine: Engine, chunk_id: str, to_node: str | None, *, epoch: int, at: int) -> None:
    _insert(
        engine,
        s.chunk_migrations,
        migration_id=f"mg_{chunk_id}_{epoch}",
        chunk_id=chunk_id,
        from_node_id=None,
        from_graph_id="gr_1",
        to_graph_id="gr_1",
        landed_node_id=to_node,
        epoch=epoch,
        recorded_at=_at(at),
    )


def _restart(engine: Engine, chunk_id: str, to_node: str, *, epoch: int, at: int) -> None:
    _insert(
        engine,
        s.chunk_restarts,
        chunk_id=chunk_id,
        graph_id="gr_1",
        from_node_id=None,
        to_node_id=to_node,
        epoch=epoch,
        restarted_by="op",
        recorded_at=_at(at),
    )


def _graph(hub: HubHarness) -> None:
    with hub.engine.begin() as conn:
        seed_graph(conn, "gr_1", at=_T0)
        for node_id, executor in (("nd_run", "runner"), ("nd_hub", "hub")):
            conn.execute(
                insert(s.graph_nodes).values(
                    stamp(
                        s.graph_nodes,
                        node_id=node_id,
                        graph_id="gr_1",
                        name=node_id,
                        executor=executor,
                        session="resume",
                        judged_by="worker",
                    )
                )
            )


def _runner_chunks(hub: HubHarness, count: int) -> None:
    """Live chunks standing at a runner node, one of them bounced back from a hub node."""
    for index in range(count):
        chunk_id = f"ch_run_{index}"
        _mint(hub, chunk_id)
        _transition(hub.engine, chunk_id, "nd_run", epoch=1, at=1)
    _mint(hub, "ch_bounced")
    _transition(hub.engine, "ch_bounced", "nd_hub", epoch=1, at=1)
    _transition(hub.engine, "ch_bounced", "nd_run", epoch=2, at=2)


def _hub_chunks(hub: HubHarness) -> None:
    for chunk_id in ("ch_hub_transition", "ch_hub_migration", "ch_hub_restart"):
        _mint(hub, chunk_id)
    _transition(hub.engine, "ch_hub_transition", "nd_hub", epoch=1, at=1)
    _transition(hub.engine, "ch_hub_migration", "nd_run", epoch=1, at=1)
    _migrate(hub.engine, "ch_hub_migration", "nd_hub", epoch=2, at=2)
    _transition(hub.engine, "ch_hub_restart", "nd_run", epoch=1, at=1)
    _restart(hub.engine, "ch_hub_restart", "nd_hub", epoch=2, at=2)
    # A migration to the graph's entry (no landing node) after a hub step leaves the hub.
    _mint(hub, "ch_left_by_migration")
    _transition(hub.engine, "ch_left_by_migration", "nd_hub", epoch=1, at=1)
    _migrate(hub.engine, "ch_left_by_migration", None, epoch=2, at=2)
    # A restart off the hub node leaves it; a terminal chunk, a grouped-away one, and two held at the hub node derive
    # something other than delivering.
    _mint(hub, "ch_left_by_restart")
    _transition(hub.engine, "ch_left_by_restart", "nd_hub", epoch=1, at=1)
    _restart(hub.engine, "ch_left_by_restart", "nd_run", epoch=2, at=2)
    _mint(hub, "ch_stopped")
    _transition(hub.engine, "ch_stopped", "nd_hub", epoch=1, at=1)
    _insert(hub.engine, s.chunk_stopped, chunk_id="ch_stopped", stopped_at=_at(3))
    _mint(hub, "ch_done")
    _transition(hub.engine, "ch_done", "nd_hub", epoch=1, at=1)
    _transition(hub.engine, "ch_done", RESERVED_TERMINAL, epoch=2, at=2)
    _mint(hub, "ch_grouped")
    _transition(hub.engine, "ch_grouped", "nd_hub", epoch=1, at=1)
    _insert(hub.engine, s.chunk_grouped, chunk_id="ch_grouped", grouped_into="ch_hub_transition", grouped_at=_at(3))
    _mint(hub, "ch_paused")
    _transition(hub.engine, "ch_paused", "nd_hub", epoch=1, at=1)
    _insert(hub.engine, s.chunk_pause_facts, chunk_id="ch_paused", paused=True, set_at=_at(3), set_by="op")
    _mint(hub, "ch_needs_human")
    _transition(hub.engine, "ch_needs_human", "nd_hub", epoch=1, at=1)
    _insert(
        hub.engine,
        s.escalations,
        chunk_id="ch_needs_human",
        epoch=1,
        takeover_command="resume",
        recorded_at=_at(3),
    )
    # An exact (recorded_at, epoch) tie across families, the residue the derivation settles.
    _mint(hub, "ch_tied")
    _transition(hub.engine, "ch_tied", "nd_hub", epoch=1, at=5)
    _restart(hub.engine, "ch_tied", "nd_run", epoch=1, at=5)


def _terminal_chunks(hub: HubHarness, count: int) -> None:
    """Stopped chunks at the hub node, and grouped-away ones — both outside the live set."""
    for index in range(count):
        for kind in ("stopped", "grouped"):
            chunk_id = f"ch_{kind}_extra_{index}"
            _mint(hub, chunk_id)
            _transition(hub.engine, chunk_id, "nd_hub", epoch=1, at=1)
            if kind == "stopped":
                _insert(hub.engine, s.chunk_stopped, chunk_id=chunk_id, stopped_at=_at(3))
            else:
                _insert(hub.engine, s.chunk_grouped, chunk_id=chunk_id, grouped_into="ch_run_0", grouped_at=_at(3))


def _hub(tmp_path: Path, *, runner: int, with_hub: bool, terminal: int = 0) -> HubHarness:
    hub = build_hub(tmp_path)
    _graph(hub)
    _runner_chunks(hub, runner)
    _terminal_chunks(hub, terminal)
    if with_hub:
        _hub_chunks(hub)
    return hub


def test_the_delivering_read_equals_the_derivations_delivering_set(tmp_path: Path) -> None:
    hub = _hub(tmp_path, runner=3, with_hub=True)
    facts = hub.default_adapter(IReadChunkFactsRepository)

    expected = sorted(
        chunk_id for chunk_id, held in facts.load_all_facts().items() if held.status() is ChunkStatus.DELIVERING
    )

    assert facts.delivering_chunk_ids() == expected
    assert facts.delivering_chunk_ids() == sorted(
        chunk_id for chunk_id, status in facts.load_live_statuses().items() if status is ChunkStatus.DELIVERING
    )
    assert {"ch_hub_transition", "ch_hub_migration", "ch_hub_restart"} <= set(expected)
    assert not {
        "ch_bounced",
        "ch_left_by_migration",
        "ch_left_by_restart",
        "ch_stopped",
        "ch_done",
        "ch_grouped",
    } & set(expected)


def test_a_live_chunk_off_a_hub_step_never_reaches_a_fact_load(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = _hub(tmp_path, runner=4, with_hub=False, terminal=2)
    loaded: list[str] = []
    load = chunk_facts_store.load_chunk_facts

    def recording(conn: Any, chunk_ids: Any, **kwargs: Any) -> Any:
        loaded.extend(chunk_ids)
        return load(conn, chunk_ids, **kwargs)

    monkeypatch.setattr(chunk_facts_store, "load_chunk_facts", recording)

    assert hub.default_adapter(IReadChunkFactsRepository).delivering_chunk_ids() == []
    assert loaded == []


def test_the_delivering_reads_rows_stay_flat_as_runner_and_terminal_chunks_grow(tmp_path: Path) -> None:
    (tmp_path / "few").mkdir()
    (tmp_path / "many").mkdir()
    few = _hub(tmp_path / "few", runner=2, with_hub=True)
    many = _hub(tmp_path / "many", runner=20, with_hub=True, terminal=15)

    def read(hub: HubHarness):
        return lambda: hub.default_adapter(IReadChunkFactsRepository).delivering_chunk_ids()

    assert count_rows_read(few.engine, read(few)) == count_rows_read(many.engine, read(many))
