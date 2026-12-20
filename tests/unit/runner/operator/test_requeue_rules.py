"""The operator requeue rule, pinned by value: which chunks it clears, which it refuses, and
in what order the refusals apply."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from winter_fleet.runner.leases.chunk_hold import ChunkHoldFacts
from winter_fleet.runner.leases.escalations import ParkedEscalation
from winter_fleet.runner.operator.requeue import (
    REQUEUE_REFUSALS,
    ChunkNotRequeueable,
    RequeueBlockedByOpenTakeover,
    RequeueMark,
    RequeueScope,
    RequeueStanding,
    requeue_mark,
)

_AT = datetime(2026, 7, 1, 12, 0, tzinfo=UTC)
_ESCALATION = ParkedEscalation(
    lease_id="lease_1", chunk_id="ch_1", node_id="nd_build", epoch=1, session_id="sess-a", closed_at=_AT
)


_SCOPE = RequeueScope(chunk_id="ch_1", open_escalation=_ESCALATION)
_UNSEEN = RequeueScope(chunk_id="ch_1", open_escalation=None)


def _facts(
    *,
    takeover: bool = False,
    recovering: bool = False,
    pending: bool = False,
    escalations: frozenset[str] = frozenset({"lease_1"}),
    held: bool = True,
) -> ChunkHoldFacts:
    return ChunkHoldFacts(
        takeover_open=takeover,
        recovery_pending=recovering,
        active_lease=None,
        requeue_pending=pending,
        escalation_lease_ids=escalations,
        binding_held=held,
        ask_unparked=False,
        shell_quarantined=False,
    )


def test_an_escalated_chunk_holding_an_environment_gets_its_mark() -> None:
    assert requeue_mark(_SCOPE, _facts(), at=_AT) == RequeueMark(chunk_id="ch_1", at=_AT)


def test_the_mark_carries_the_persons_note() -> None:
    assert requeue_mark(_SCOPE, _facts(), at=_AT, note="use the v2 schema") == RequeueMark(
        chunk_id="ch_1", at=_AT, note="use the v2 schema"
    )


@pytest.mark.parametrize("note", ["", "  \n\t"])
def test_a_blank_note_is_no_note(note: str) -> None:
    assert requeue_mark(_SCOPE, _facts(), at=_AT, note=note) == RequeueMark(chunk_id="ch_1", at=_AT)


def test_a_shell_quarantine_does_not_refuse_the_requeue() -> None:
    assert requeue_mark(_SCOPE, replace(_facts(), shell_quarantined=True), at=_AT) == RequeueMark(
        chunk_id="ch_1", at=_AT
    )


def test_a_requeue_over_one_already_pending_yields_no_mark() -> None:
    """Legal and idempotent: a second request while one is pending changes nothing."""
    assert requeue_mark(_SCOPE, _facts(pending=True), at=_AT) is None


def test_a_pending_requeue_stays_a_no_op_while_a_recovery_or_release_is_pending() -> None:
    assert requeue_mark(_SCOPE, _facts(pending=True, recovering=True, escalations=frozenset()), at=_AT) is None


def test_a_pending_requeue_does_not_soften_an_earlier_refusal() -> None:
    with pytest.raises(ChunkNotRequeueable):
        requeue_mark(_UNSEEN, _facts(pending=True), at=_AT)
    with pytest.raises(ChunkNotRequeueable):
        requeue_mark(_SCOPE, _facts(pending=True, held=False), at=_AT)
    with pytest.raises(RequeueBlockedByOpenTakeover):
        requeue_mark(_SCOPE, _facts(takeover=True, pending=True), at=_AT)


def test_an_open_takeover_refuses() -> None:
    with pytest.raises(RequeueBlockedByOpenTakeover, match="end the interactive session"):
        requeue_mark(_SCOPE, _facts(takeover=True), at=_AT)


def test_no_open_escalation_refuses() -> None:
    with pytest.raises(ChunkNotRequeueable, match="is not needs_human"):
        requeue_mark(_UNSEEN, _facts(), at=_AT)


def test_no_held_environment_refuses_toward_the_hub() -> None:
    with pytest.raises(ChunkNotRequeueable, match="holds no environment on this runner — requeue it at the hub"):
        requeue_mark(_SCOPE, _facts(held=False), at=_AT)


def test_a_pending_recovery_or_release_refuses_with_its_own_reason() -> None:
    with pytest.raises(ChunkNotRequeueable, match="is recovering or releasing its binding"):
        requeue_mark(_SCOPE, _facts(recovering=True), at=_AT)


@pytest.mark.parametrize("live", [frozenset[str](), frozenset({"lease_2"})], ids=["closed", "replaced"])
def test_an_observed_escalation_that_is_no_longer_open_refuses(live: frozenset[str]) -> None:
    with pytest.raises(ChunkNotRequeueable, match="escalation changed"):
        requeue_mark(_SCOPE, _facts(escalations=live), at=_AT)


@pytest.mark.parametrize(
    ("scope", "facts", "standing"),
    [
        (_UNSEEN, _facts(takeover=True, held=False, recovering=True), RequeueStanding.TAKEN_OVER),
        (_UNSEEN, _facts(held=False, recovering=True), RequeueStanding.NOT_NEEDS_HUMAN),
        (_SCOPE, _facts(held=False, pending=True, recovering=True), RequeueStanding.UNHELD),
        (_SCOPE, _facts(pending=True, recovering=True), RequeueStanding.PENDING),
        (_SCOPE, _facts(recovering=True, escalations=frozenset()), RequeueStanding.RECOVERING),
        (_SCOPE, _facts(escalations=frozenset()), RequeueStanding.ESCALATION_CHANGED),
        (_SCOPE, _facts(), RequeueStanding.REQUEUEABLE),
    ],
)
def test_the_standings_apply_in_precedence_order(
    scope: RequeueScope, facts: ChunkHoldFacts, standing: RequeueStanding
) -> None:
    assert scope.standing(facts) is standing


def test_every_standing_names_its_refusal() -> None:
    assert set(REQUEUE_REFUSALS) == set(RequeueStanding)
    assert {standing for standing, refusal in REQUEUE_REFUSALS.items() if refusal is None} == {
        RequeueStanding.PENDING,
        RequeueStanding.REQUEUEABLE,
    }
