"""A hub node's unauthored values resolve through one chain: the node's own value, else the hub's ``[node_defaults]``
setting, else that setting's built-in default."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from blizzard.foundation.clock import FixedClock
from blizzard.foundation.config_keys import ConfigView
from blizzard.foundation.flow_outcomes import FlowOutcome
from blizzard.hub.config import NodeDefaultsConfig
from blizzard.hub.delivery.flow_turn import stuck_escalation
from blizzard.hub.domain.chunk.model import HubNodePollFact
from blizzard.hub.domain.delivery.flows import PollPolicy, is_stuck
from blizzard.hub.domain.delivery.node_defaults import HubNodeDefaults
from blizzard.hub.domain.graph.authoring import Reification
from blizzard.hub.domain.graph.model import GraphDoc, Node

_AT = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
_CUT_OFF = FlowOutcome.CUT_OFF.value


def _setting(**values: int) -> HubNodeDefaults:
    return NodeDefaultsConfig.of(ConfigView.unchecked(values)).node_defaults()


def _built_in() -> HubNodeDefaults:
    return NodeDefaultsConfig.of(ConfigView.blank()).node_defaults()


def _deliver() -> Node:
    doc = GraphDoc.of(
        {
            "name": "t",
            "entry": "deliver",
            "nodes": {
                "deliver": {
                    "executor": "hub",
                    "action": "land",
                    "judgement": {"choices": {"failure": {"description": "x", "to": "done"}}},
                }
            },
        }
    )
    node = Reification.of(doc, FixedClock(_AT)).graph.node_by_name("deliver")
    assert node is not None
    return node


def test_bounce_cap_is_the_node_s_then_the_setting_then_the_default() -> None:
    authored = replace(_deliver(), bounce_cap=9)
    assert _setting(bounce_cap=7).bounce_cap_of(authored.bounce_cap) == 9
    assert _setting(bounce_cap=7).bounce_cap_of(_deliver().bounce_cap) == 7
    assert _built_in().bounce_cap_of(_deliver().bounce_cap) == 5


def test_poll_interval_is_the_node_s_then_the_setting_then_the_default() -> None:
    authored = replace(_deliver(), poll_interval_seconds=15)
    assert PollPolicy.of(authored, _setting(poll_interval_seconds=45)).interval == timedelta(seconds=15)
    assert PollPolicy.of(_deliver(), _setting(poll_interval_seconds=45)).interval == timedelta(seconds=45)
    assert PollPolicy.of(_deliver(), _built_in()).interval == timedelta(seconds=30)


def test_poll_timeout_is_the_node_s_then_the_setting_then_the_default() -> None:
    authored = replace(_deliver(), poll_timeout_seconds=90)
    assert PollPolicy.of(authored, _setting(poll_timeout_seconds=600)).timeout == timedelta(seconds=90)
    assert PollPolicy.of(_deliver(), _setting(poll_timeout_seconds=600)).timeout == timedelta(seconds=600)
    assert PollPolicy.of(_deliver(), _built_in()).timeout == timedelta(hours=3)


def test_no_node_polls_at_the_setting_then_the_default() -> None:
    assert PollPolicy.of(None, _setting(poll_interval_seconds=45)).interval == timedelta(seconds=45)
    assert PollPolicy.of(None, _built_in()).interval == timedelta(seconds=30)


def test_stuck_after_is_the_setting_then_the_default() -> None:
    two = [_CUT_OFF, _CUT_OFF]
    assert is_stuck(two, _setting(stuck_after=2))
    assert not is_stuck(two, _built_in())
    assert is_stuck([*two, _CUT_OFF], _built_in())


def test_park_poll_floor_is_the_setting_then_the_default() -> None:
    parked = HubNodePollFact(node_id="nd", epoch=1, polled_at=_AT, kind="awaiting-merge")
    assert PollPolicy.of(_deliver(), _setting(park_poll_floor_seconds=300)).due_at(parked) == _AT + timedelta(minutes=5)
    assert PollPolicy.of(_deliver(), _built_in()).due_at(parked) == _AT + timedelta(minutes=2)


def test_the_stuck_escalation_names_the_configured_threshold() -> None:
    escalation = stuck_escalation(_deliver(), stuck_after=7, deadline_seconds=300, build_bound=60)
    assert "was cut off on each of its last 7 turns" in escalation.detail


def test_a_node_s_own_ci_reruns_wins_over_the_setting() -> None:
    authored = replace(_deliver(), ci_reruns=0)
    assert _setting(ci_reruns=3).ci_reruns_of(authored.ci_reruns) == 0


def test_a_node_without_ci_reruns_takes_the_hub_setting() -> None:
    assert _setting(ci_reruns=3).ci_reruns_of(_deliver().ci_reruns) == 3


def test_ci_reruns_falls_back_to_one_where_neither_node_nor_setting_sets_it() -> None:
    assert _built_in().ci_reruns_of(_deliver().ci_reruns) == 1
