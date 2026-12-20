"""Which gate ``ChunkFacts`` reads as the newest unconsumed one, and as the live one (unit tier)."""

from __future__ import annotations

from dataclasses import replace

import pytest

from tests.support.completion_facts import AT_BUILD, decision_fact
from winter_fleet.hub.domain.chunk.model import DecisionFact


@pytest.mark.parametrize("order", [("dec_1", "dec_2"), ("dec_2", "dec_1")])
def test_a_submission_instant_tie_is_broken_by_the_decision_id(order: tuple[str, str]) -> None:
    facts = replace(AT_BUILD, decisions=[decision_fact(decision_id) for decision_id in order])

    unclosed, live = facts.unclosed_decision(), facts.live_gate()

    assert unclosed is not None and unclosed.decision_id == "dec_2"
    assert live == unclosed


def test_a_resolved_newest_gate_leaves_no_live_gate_behind_an_older_unresolved_one() -> None:
    decisions: list[DecisionFact] = [decision_fact("dec_1"), decision_fact("dec_2", resolved=True)]

    assert replace(AT_BUILD, decisions=decisions).live_gate() is None
