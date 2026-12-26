"""Requeue decides and writes in one locked unit."""

from dataclasses import replace
from typing import Any
from unittest.mock import Mock

import pytest

from tests.support.acts import person
from tests.support.completion_facts import AT_BUILD, CHUNK, GRAPH, T1, arrived_at, decision_fact
from tests.support.fake_transactions import FakeTransactions
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.hub.domain.chunk.errors import ChunkNotFound
from winter_fleet.hub.domain.chunk.model import EscalationFact
from winter_fleet.hub.domain.chunk.ports.decisions import DecisionWrite
from winter_fleet.hub.domain.execution.decisions import NotEscalated, RequeueService


def _service(**collaborators: Any) -> RequeueService:
    """A requeue service over mocks, any of which a test may supply."""
    collaborators.setdefault("clock", FixedClock(T1))
    collaborators.setdefault("transactions", FakeTransactions())
    for name in ("facts", "movement", "route", "decisions", "record", "graphs", "acts", "events"):
        collaborators.setdefault(name, Mock())
    collaborators.setdefault("closer_available", Mock(return_value=False))
    return RequeueService(**collaborators)


@pytest.mark.parametrize("routed", [True, False])
def test_requeue_uses_locked_token_and_releases_only_a_present_route(routed: bool) -> None:
    transactions = FakeTransactions()
    facts = Mock()
    facts.load_facts.return_value = replace(AT_BUILD, escalations=[EscalationFact(epoch=1, recorded_at=T1)])
    movement = Mock()
    movement.record_requeue.return_value = 42
    route = Mock()
    route.route_of.return_value = object() if routed else None
    record, graphs = Mock(), Mock()
    record.get.return_value = CHUNK
    graphs.get.return_value = GRAPH
    service = _service(
        facts=facts, transactions=transactions, movement=movement, route=route, record=record, graphs=graphs
    )

    assert service.requeue(CHUNK, by=person("person"), note="hello") == 42
    assert transactions.locked_chunks == [[CHUNK.chunk_id]]
    transaction = facts.load_facts.call_args.kwargs["transaction"]
    assert transaction is not None
    facts.load_facts.assert_called_once_with(CHUNK.chunk_id, transaction=transaction)
    route.route_of.assert_called_once_with(CHUNK.chunk_id, transaction=transaction)
    assert movement.record_requeue.call_args.kwargs["transaction"] is transaction
    if routed:
        assert route.record_route_released.call_args.kwargs["transaction"] is transaction
    else:
        route.record_route_released.assert_not_called()


@pytest.mark.parametrize("missing", [True, False])
def test_requeue_refuses_without_writes(missing: bool) -> None:
    facts = Mock()
    facts.load_facts.return_value = None if missing else AT_BUILD
    movement, route = Mock(), Mock()
    service = _service(facts=facts, movement=movement, route=route)
    with pytest.raises(ChunkNotFound if missing else NotEscalated):
        service.requeue(CHUNK, by=person("person"))
    movement.record_requeue.assert_not_called()
    route.route_of.assert_not_called()


def test_requeue_at_a_gate_reads_and_opens_in_the_locked_unit() -> None:
    at_gate = replace(arrived_at("nd_gate", epoch=1), escalations=[EscalationFact(epoch=1, recorded_at=T1)])
    facts, record, graphs, decisions = Mock(), Mock(), Mock(), Mock()
    facts.load_facts.return_value = at_gate
    # Re-pinned since the caller loaded CHUNK: the gate resolves from the locked record.
    record.get.return_value = replace(CHUNK, graph_id="gr_repinned")
    graphs.get.return_value = GRAPH
    decisions.record_decision.return_value = DecisionWrite(wrote=True)

    _service(facts=facts, record=record, graphs=graphs, decisions=decisions).requeue(CHUNK, by=person("person"))

    transaction = facts.load_facts.call_args_list[0].kwargs["transaction"]
    assert all(call.kwargs["transaction"] is transaction for call in facts.load_facts.call_args_list)
    record.get.assert_called_once_with(CHUNK.chunk_id, transaction=transaction)
    graphs.get.assert_called_once_with("gr_repinned")
    written = decisions.record_decision.call_args.kwargs
    assert written["transaction"] is transaction
    assert (written["node_id"], written["epoch"], written["claimant"]) == ("nd_gate", 1, None)


def test_requeue_adds_no_decision_to_a_visit_still_holding_one() -> None:
    held = replace(
        arrived_at("nd_gate", epoch=1, decisions=[decision_fact(resolved=True)]),
        escalations=[EscalationFact(epoch=1, recorded_at=T1)],
    )
    facts, record, graphs, decisions = Mock(), Mock(), Mock(), Mock()
    facts.load_facts.return_value = held
    record.get.return_value = CHUNK
    graphs.get.return_value = GRAPH

    _service(facts=facts, record=record, graphs=graphs, decisions=decisions).requeue(CHUNK, by=person("person"))

    decisions.record_decision.assert_not_called()
