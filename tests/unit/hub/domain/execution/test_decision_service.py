"""A gate submission replays on any decision at its key, read under the chunk's lock."""

from unittest.mock import Mock

import pytest

from tests.support.acts import RecordedActs
from tests.support.completion_facts import BUILD, CHUNK, GRAPH, T1, arrived_at, decision_fact
from tests.support.fake_transactions import FakeTransactions
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.node_steps import ApplyOutcome
from winter_fleet.hub.domain.execution.decisions import DecisionService
from winter_fleet.hub.domain.execution.submissions import GateSubmission


@pytest.mark.parametrize("closed", [True, False])
def test_a_decision_at_the_key_that_the_probe_missed_replays_without_a_write(closed: bool) -> None:
    facts, route, decisions = Mock(), Mock(), Mock()
    held = decision_fact(node_id=BUILD.node_id, closed=closed)
    facts.load_facts.return_value = arrived_at(BUILD.node_id, epoch=1, decisions=[held])
    route.route_of.return_value = None
    decisions.find_decision.return_value = None
    service = DecisionService(
        facts=facts,
        route=route,
        decisions=decisions,
        transactions=FakeTransactions().as_port(),
        retired=Mock(),
        clock=FixedClock(T1),
        closer_available=Mock(return_value=False),
        events=Mock(),
        acts=RecordedActs(),
    )
    submission = GateSubmission(from_node_id=BUILD.node_id, epoch=1, runner_id="r1")

    result = service.submit(CHUNK, GRAPH, submission, produces_mode="warn")

    assert result.outcome is ApplyOutcome.PARKED_AT_GATE and result.decision_id is None
    decisions.record_decision.assert_not_called()
