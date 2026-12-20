"""The ask's rules, pinned by value: which asks are accepted, and which open asks a newer
unforwarded ask on the same lease supersedes."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tests.support.takeover_unit import record_ask_in_unit
from winter_fleet.runner.leases.asks import (
    ASK_TRANSITIONS,
    AskDuringRecovery,
    AskOnClosedLease,
    AskState,
    OpenAsk,
    ask_states,
    check_askable,
    newest_unforwarded,
    open_asks_of,
)
from winter_fleet.runner.leases.chunk_hold import ChunkHoldFacts
from winter_fleet.runner.leases.model import Lease
from winter_fleet.runner.leases.worker_lease import WorkerLease

_AT = datetime(2026, 7, 1, 12, 0, tzinfo=UTC)


def _lease() -> Lease:
    return Lease(
        lease_id="lease_1",
        chunk_id="ch_1",
        graph_id="gr_1",
        node_id="nd_build",
        node_name="build",
        epoch=1,
        retries_max=2,
        created_at=_AT,
    )


def _ask(question_id: str, *, lease_id: str = "lease_1", minutes: int = 0) -> OpenAsk:
    return OpenAsk(
        lease_id=lease_id,
        chunk_id="ch_1",
        question_id=question_id,
        question="q?",
        options=[],
        session_id=None,
        asked_at=_AT + timedelta(minutes=minutes),
    )


# --- check_askable ------------------------------------------------------------------------


def _facts(*, live: Lease | None, recovering: bool = False) -> ChunkHoldFacts:
    return ChunkHoldFacts(
        takeover_open=False,
        recovery_pending=recovering,
        active_lease=live,
        requeue_pending=False,
        escalation_lease_ids=frozenset(),
        binding_held=True,
        ask_unparked=False,
        shell_quarantined=False,
    )


def test_an_ask_on_the_active_lease_is_accepted() -> None:
    """Whatever the active lease is doing — parked on an earlier question or backing off, as a
    forced takeover's session finds it — the ask is accepted; the next resume parks it."""
    check_askable(WorkerLease(lease=_lease(), active=True), _facts(live=_lease()))


def test_a_shell_quarantine_does_not_refuse_an_ask() -> None:
    check_askable(WorkerLease(lease=_lease(), active=True), replace(_facts(live=_lease()), shell_quarantined=True))


def test_an_ask_on_a_takeovers_closed_reference_lease_is_refused() -> None:
    with pytest.raises(AskOnClosedLease, match="never forwarded"):
        check_askable(WorkerLease(lease=_lease(), active=False), _facts(live=None, recovering=True))


@pytest.mark.parametrize("live", [None, replace(_lease(), lease_id="lease_2")], ids=["none", "replaced"])
def test_an_ask_on_a_lease_no_longer_live_is_refused_as_closed_even_while_recovering(live: Lease | None) -> None:
    with pytest.raises(AskOnClosedLease, match="lease_1 is closed"):
        check_askable(WorkerLease(lease=_lease(), active=True), _facts(live=live, recovering=True))


def test_an_ask_during_a_recovery_or_release_is_refused_for_that_reason() -> None:
    with pytest.raises(AskDuringRecovery, match="ch_1 is recovering or releasing its binding"):
        check_askable(WorkerLease(lease=_lease(), active=True), _facts(live=_lease(), recovering=True))


# --- ask states ---------------------------------------------------------------------------


def test_only_the_newest_unforwarded_ask_per_lease_stays_open() -> None:
    newer, older = _ask("q_2", minutes=5), _ask("q_1")
    assert open_asks_of([newer, older], forwarded=[]) == [newer]


def test_forwarded_asks_are_never_superseded() -> None:
    unforwarded, parked = _ask("q_3", minutes=9), _ask("q_2", minutes=5)
    superseded = _ask("q_1")
    assert open_asks_of([unforwarded, parked, superseded], forwarded=["q_2"]) == [unforwarded, parked]


def test_a_superseded_ask_stays_superseded_once_the_newer_ask_is_forwarded_or_answered() -> None:
    newer, older = _ask("q_2", minutes=5), _ask("q_1")
    assert open_asks_of([newer, older], forwarded=["q_2"]) == [newer]
    assert open_asks_of([newer, older], forwarded=["q_2"], answered=["q_2"]) == []
    assert ask_states([newer, older], forwarded=["q_2"], answered=["q_2"]) == {
        "q_2": AskState.ANSWERED,
        "q_1": AskState.SUPERSEDED,
    }


def test_asks_on_different_leases_never_supersede_each_other() -> None:
    mine, theirs = _ask("q_2", minutes=5), _ask("q_1", lease_id="lease_2")
    assert open_asks_of([mine, theirs], forwarded=[]) == [mine, theirs]


def test_a_single_ask_is_kept_as_is() -> None:
    only = _ask("q_1")
    assert open_asks_of([only], forwarded=[]) == [only]
    assert open_asks_of([], forwarded=["q_1"]) == []


def test_only_the_newest_ask_is_forwarded_and_only_until_it_is() -> None:
    newer, older = _ask("q_2", minutes=5), _ask("q_1")
    assert newest_unforwarded([newer, older], forwarded=[]) == newer
    assert newest_unforwarded([newer, older], forwarded=["q_2"]) is None
    assert newest_unforwarded([], forwarded=[]) is None


_TIMELINES = (
    (("ask", "q_1"), ("ask", "q_2"), ("park", "q_2"), ("resume", "q_2")),
    (("ask", "q_1"), ("park", "q_1"), ("resume", "q_1"), ("ask", "q_2"), ("park", "q_2")),
    (("ask", "q_1"), ("park", "q_1"), ("ask", "q_2"), ("resume", "q_1"), ("park", "q_2")),
)


@pytest.mark.parametrize("timeline", _TIMELINES)
def test_each_derived_state_change_is_one_the_transition_table_declares(timeline: tuple[tuple[str, str], ...]) -> None:
    """The derivation agrees with :data:`ASK_TRANSITIONS`: as asks, parks, and resumes land, each ask
    moves only along a declared edge, and a superseded ask never leaves its state."""
    asks: list[OpenAsk] = []
    forwarded: set[str] = set()
    answered: set[str] = set()
    states: dict[str, AskState] = {}
    for minute, (event, question_id) in enumerate(timeline):
        if event == "ask":
            asks.insert(0, _ask(question_id, minutes=minute))
        if event == "park":
            forwarded.add(question_id)
        elif event == "resume":
            answered.add(question_id)
        now = ask_states(asks, forwarded=forwarded, answered=answered)
        for asked, state in now.items():
            before = states.get(asked, AskState.UNFORWARDED)
            assert state == before or state in ASK_TRANSITIONS[before], (asked, before, state)
        states = now


def test_only_an_unforwarded_ask_can_be_superseded() -> None:
    assert AskState.SUPERSEDED in ASK_TRANSITIONS[AskState.UNFORWARDED]
    assert ASK_TRANSITIONS[AskState.FORWARDED] == frozenset({AskState.ANSWERED})
    assert ASK_TRANSITIONS[AskState.ANSWERED] == ASK_TRANSITIONS[AskState.SUPERSEDED] == frozenset()


def test_unforwarded_ask_reads_a_flat_number_of_rows_whatever_the_ask_history(tmp_path: Path):
    from datetime import UTC, datetime

    from tests.support.runner_fakes import make_store
    from tests.support.runner_mint import new_mint
    from tests.support.scaffolding import count_rows_read
    from winter_fleet.runner.leases.model import NewLease

    at = datetime(2026, 7, 16, tzinfo=UTC)

    def at_depth(depth: int, path: Path):
        path.mkdir()
        store = make_store(f"sqlite:///{path / 'runner.db'}")
        store.record_mint(
            new_mint(
                NewLease(
                    lease_id="lease_1",
                    chunk_id="ch_1",
                    graph_id="g",
                    node_id="n",
                    node_name="node",
                    epoch=1,
                    retries_max=1,
                    created_at=at,
                )
            )
        )
        for n in range(depth):
            record_ask_in_unit(
                store, lease_id="lease_1", chunk_id="ch_1", question_id=f"q{n}", question="?", options=[], asked_at=at
            )
            if n % 2 == 0 and n < depth - 1:
                store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id=f"q{n}", parked_at=at)
        ask = store.unforwarded_ask("lease_1")
        return count_rows_read(store.engine, lambda: store.unforwarded_ask("lease_1")), ask.question_id if ask else None

    shallow_rows, shallow = at_depth(2, tmp_path / "shallow")
    deep_rows, deep = at_depth(9, tmp_path / "deep")

    assert shallow == "q1" and deep == "q8"
    assert shallow_rows == deep_rows == 1
