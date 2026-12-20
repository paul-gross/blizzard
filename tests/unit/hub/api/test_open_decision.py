"""The ``decision-opened`` announcement from hand-built values (unit tier): only a live,
unresolved gate is announced, from the facts and chunk passed in."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import cast

import pytest

from tests.support.completion_facts import AT_BUILD, CHUNK, decision_fact
from winter_fleet.hub.api.chunks import OpenDecision
from winter_fleet.hub.domain.chunk.model import DecisionFact
from winter_fleet.hub.domain.projects.model import ProjectId
from winter_fleet.hub.events.broker import EventBroker


@dataclass
class _Broker:
    opened: list[tuple[str, str, str | None, str | None]] = field(
        default_factory=list[tuple[str, str, str | None, str | None]]
    )

    def publish_decision_opened(
        self, chunk_id: str, decision_id: str, *, key: str | None = None, project_id: str | None = None
    ) -> int:
        self.opened.append((chunk_id, decision_id, key, project_id))
        return len(self.opened)


def _announced(decisions: list[DecisionFact]) -> list[tuple[str, str, str | None, str | None]]:
    broker = _Broker()
    chunk = replace(CHUNK, project_id=ProjectId("prj_1"))
    OpenDecision(cast(EventBroker, broker)).publish(chunk.chunk_id, replace(AT_BUILD, decisions=decisions), chunk)
    return broker.opened


def test_an_open_gate_is_announced() -> None:
    assert _announced([decision_fact("dec_1")]) == [("chk_1", "dec_1", "decisions:dec_1", "prj_1")]


@pytest.mark.parametrize(
    "decisions",
    [[decision_fact(resolved=True)], [decision_fact(closed=True)], []],
    ids=["resolved", "closed", "no-gate"],
)
def test_no_live_gate_announces_nothing(decisions: list[DecisionFact]) -> None:
    assert _announced(decisions) == []


def test_a_gate_of_a_chunk_that_is_gone_names_no_project() -> None:
    broker = _Broker()

    OpenDecision(cast(EventBroker, broker)).publish("chk_1", replace(AT_BUILD, decisions=[decision_fact()]), None)

    assert broker.opened == [("chk_1", "dec_1", "decisions:dec_1", None)]
