"""``list_open_decisions`` lists only gates still awaiting a resolution: a gate a transition
closed undecided, or whose chunk is stopped or done, has left the open list (component tier)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine

from tests.support.chunk_stores import ChunkStores
from tests.support.scaffolding import (
    chunk_stores,
    chunk_unit,
    hub_store_connections,
    migrate_to,
    seed_chunk_record,
    seed_graph,
)
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.hub.domain.chunk.model import (
    Chunk,
    ChunkFacts,
    ChunkVerb,
    DecisionChoice,
    decide_close_enqueue,
    verb_legal_from,
)
from winter_fleet.hub.domain.chunk.ports.decisions import DecisionWrite
from winter_fleet.hub.domain.chunk.ports.fence import EpochAdmission
from winter_fleet.hub.domain.graph.model import RESERVED_TERMINAL

_T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _store_with_gate(tmp_path: Path, chunk_id: str = "ch_1", *, imposed_by_runner_id: str | None = None) -> ChunkStores:
    return _gate(tmp_path, chunk_id, imposed_by_runner_id=imposed_by_runner_id)[0]


def _gate(tmp_path: Path, chunk_id: str, *, imposed_by_runner_id: str | None) -> tuple[ChunkStores, Engine]:
    _, engine = migrate_to(tmp_path, "head")
    with engine.begin() as conn:
        seed_graph(conn, "gr_1", at=_T0)
    store = chunk_stores(engine, FixedClock(_T0))
    seed_chunk_record(store, Chunk(chunk_id=chunk_id, graph_id="gr_1", work_refs=[], minted_at=_T0))
    with chunk_unit(hub_store_connections(engine), chunk_id) as tx:
        store.decisions.record_decision(
            imposed_by_runner_id=imposed_by_runner_id,
            decision_id="dec_1",
            chunk_id=chunk_id,
            node_id="nd_1",
            node_name="n",
            epoch=1,
            choices=[DecisionChoice(name="ok", description="d")],
            at=_T0,
            artifacts=[],
            close_decision=decide_close_enqueue([], lambda _: True),
            admission=EpochAdmission.AT_OR_ABOVE,
            terminal=False,
            transaction=tx,
        )
    return store, engine


def _transition(store: ChunkStores, engine: Engine, *, to_node_id: str, decision_id: str | None) -> None:
    with chunk_unit(hub_store_connections(engine), "ch_1") as tx:
        store.movement.record_transition(
            transition_id="tr_1",
            chunk_id="ch_1",
            from_node_id="nd_1",
            to_node_id=to_node_id,
            choice_name="ok",
            epoch=1,
            runner_id="r1",
            at=_T0,
            artifacts=[],
            close_decision=decide_close_enqueue([], lambda _: True),
            decision_id=decision_id,
            admission=EpochAdmission.AT_OR_ABOVE,
            terminal=False,
            transaction=tx,
            starts_next=False,
        )


def _open_ids(store: ChunkStores) -> list[str]:
    return [d.decision_id for d in store.decisions.list_open_decisions()]


def test_an_unresolved_gate_on_a_live_chunk_is_open(tmp_path: Path) -> None:
    assert _open_ids(_store_with_gate(tmp_path)) == ["dec_1"]


def test_a_gate_a_transition_closed_undecided_leaves_the_open_list(tmp_path: Path) -> None:
    store, engine = _gate(tmp_path, "ch_1", imposed_by_runner_id=None)
    _transition(store, engine, to_node_id="nd_2", decision_id="dec_1")

    assert _open_ids(store) == []


def test_a_gate_on_a_stopped_chunk_leaves_the_open_list(tmp_path: Path) -> None:
    store, engine = _gate(tmp_path, "ch_1", imposed_by_runner_id=None)
    with chunk_unit(hub_store_connections(engine), "ch_1") as tx:
        store.lifecycle.record_stop("ch_1", by="op", at=_T0, waiting=(), transaction=tx)

    assert _open_ids(store) == []


def test_a_gate_on_a_chunk_done_by_a_terminal_transition_leaves_the_open_list(tmp_path: Path) -> None:
    store, engine = _gate(tmp_path, "ch_1", imposed_by_runner_id=None)
    _transition(store, engine, to_node_id=RESERVED_TERMINAL, decision_id=None)

    assert _open_ids(store) == []


def _stop(store: ChunkStores, engine: Engine) -> None:
    with chunk_unit(hub_store_connections(engine), "ch_1") as tx:
        store.lifecycle.record_stop("ch_1", by="op", at=_T0, waiting=(), transaction=tx)


def _finish(store: ChunkStores, engine: Engine) -> None:
    _transition(store, engine, to_node_id=RESERVED_TERMINAL, decision_id=None)


@pytest.mark.parametrize("end", [None, _stop, _finish], ids=["live", "stopped", "done"])
def test_the_open_lists_ended_chunk_filter_agrees_with_the_models_resolve_window(
    tmp_path: Path, end: Callable[[ChunkStores, Engine], None] | None
) -> None:
    store, engine = _gate(tmp_path, "ch_1", imposed_by_runner_id=None)
    if end is not None:
        end(store, engine)

    status = ChunkFacts.or_default(store.facts.load_facts("ch_1")).status()

    assert ("dec_1" in _open_ids(store)) is verb_legal_from(ChunkVerb.RESOLVE_DECISION, status)


def _runner_imposed_ids(store: ChunkStores, runner_id: str) -> list[str]:
    return [d.decision_id for d in store.decisions.list_open_decisions(imposed_by_runner_id=runner_id)]


def test_the_runner_filter_lists_only_the_decisions_that_runner_imposed(tmp_path: Path) -> None:
    store = _store_with_gate(tmp_path, imposed_by_runner_id="rn_a")

    assert _runner_imposed_ids(store, "rn_a") == ["dec_1"]
    assert _runner_imposed_ids(store, "rn_b") == []


def test_the_runner_filter_leaves_out_a_graph_declared_gate(tmp_path: Path) -> None:
    store = _store_with_gate(tmp_path, imposed_by_runner_id=None)

    assert _open_ids(store) == ["dec_1"]
    assert _runner_imposed_ids(store, "rn_a") == []


def test_the_runner_filter_leaves_out_a_resolved_decision(tmp_path: Path) -> None:
    store, engine = _gate(tmp_path, "ch_1", imposed_by_runner_id="rn_a")
    with chunk_unit(hub_store_connections(engine), "ch_1") as unit:
        assert store.decisions.record_decision_resolution(
            "dec_1", choice="ok", resolved_by="op", at=_T0, transaction=unit
        )

    assert _runner_imposed_ids(store, "rn_a") == []


def _vacated(store: ChunkStores) -> frozenset[str]:
    facts = store.facts.load_facts("ch_1")
    assert facts is not None
    return facts.vacated_decision_ids()


def _open_at_the_key(store: ChunkStores, engine: Engine, decision_id: str, *, at: datetime) -> bool:
    vacated = _vacated(store)
    with chunk_unit(hub_store_connections(engine), "ch_1") as tx:
        written = store.decisions.record_decision(
            imposed_by_runner_id=None,
            decision_id=decision_id,
            chunk_id="ch_1",
            node_id="nd_1",
            node_name="n",
            epoch=1,
            choices=[DecisionChoice(name="ok", description="d")],
            at=at,
            artifacts=[],
            close_decision=decide_close_enqueue([], lambda _: True),
            admission=EpochAdmission.AT_OR_ABOVE,
            terminal=False,
            vacated=vacated,
            transaction=tx,
        )
    assert isinstance(written, DecisionWrite)
    return written.wrote


def test_an_unclosed_or_transition_closed_decision_blocks_its_key(tmp_path: Path) -> None:
    store, engine = _gate(tmp_path, "ch_1", imposed_by_runner_id=None)
    assert _open_at_the_key(store, engine, "dec_2", at=_T0) is False

    _transition(store, engine, to_node_id="nd_1", decision_id="dec_1")

    assert _open_at_the_key(store, engine, "dec_2", at=_T0) is False


def test_an_escalation_closed_decision_frees_its_key_and_the_newest_is_found(tmp_path: Path) -> None:
    store, engine = _gate(tmp_path, "ch_1", imposed_by_runner_id=None)
    with chunk_unit(hub_store_connections(engine), "ch_1") as tx:
        store.escalations.record_escalation(
            "ch_1",
            epoch=1,
            takeover_command="resume",
            wrapped_takeover_command="",
            cause="escalate-choice",
            detail="stuck",
            decision_id="dec_1",
            at=_T0,
            admission=EpochAdmission.AT_OR_ABOVE,
            terminal=False,
            transaction=tx,
        )

    assert _open_at_the_key(store, engine, "dec_2", at=_T0 + timedelta(seconds=1)) is True

    found = store.decisions.find_decision("ch_1", node_id="nd_1", epoch=1)
    assert found is not None and found.decision_id == "dec_2"
