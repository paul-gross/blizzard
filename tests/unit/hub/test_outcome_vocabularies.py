"""The hub's landing answers, turn outcomes and withdrawals each spell a published vocabulary member."""

from __future__ import annotations

from typing import get_args

from winter_fleet.foundation.bounce_causes import BounceCause
from winter_fleet.foundation.flow_outcomes import FlowOutcome
from winter_fleet.hub.delivery.actions.landing.combine import AWAITING_MERGE, FAILURE
from winter_fleet.hub.delivery.actions.landing.findings import (
    CONFLICT_RECORD,
    ESCALATED_RECORD,
    INHERITED_FAILURE,
    LANDED_RECORD,
)
from winter_fleet.hub.domain.delivery.flows import (
    TURN_CUT_OFF,
    TURN_ESCALATED,
    TURN_INTERRUPTED,
    TURN_SUPERSEDED,
    Withdrawal,
)
from winter_fleet.hub.domain.graph.actions import LAND, LANDED, RESERVED_WAITS
from winter_fleet.hub.domain.graph.model import HUB_DEFAULT_FAILURE_CHOICE


def test_every_landing_answer_turn_outcome_and_withdrawal_is_a_flow_outcome() -> None:
    spelled = {
        *LAND.answers,
        *RESERVED_WAITS,
        AWAITING_MERGE,
        FAILURE,
        HUB_DEFAULT_FAILURE_CHOICE,
        INHERITED_FAILURE,
        LANDED_RECORD,
        CONFLICT_RECORD,
        ESCALATED_RECORD,
        TURN_INTERRUPTED,
        TURN_CUT_OFF,
        TURN_ESCALATED,
        TURN_SUPERSEDED,
        *get_args(Withdrawal.__value__),
    }
    assert spelled <= {str(outcome) for outcome in FlowOutcome}


def test_bounce_causes_are_the_landing_answers_that_send_work_back_plus_poll_timeout() -> None:
    sends_back = LAND.answers - {LANDED} - RESERVED_WAITS
    assert {str(cause) for cause in BounceCause} == {*sends_back, "poll-timeout"}
