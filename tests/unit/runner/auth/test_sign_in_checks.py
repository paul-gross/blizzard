"""The host's checks of its signed-in people with the hub, by value: when the hub is asked, how each answer is
recorded, and what each judgement serves — over an in-memory record, a scripted hub and a clock the test moves."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from winter_fleet.foundation.clock import FixedClock
from winter_fleet.runner.auth.sign_in_checks import (
    ASK_FIRST,
    EVERYONE,
    FRESH,
    GRACE,
    RETRY,
    Confirmed,
    Held,
    SignInChecks,
    SignInRecord,
    Standing,
    ThreadBackground,
    Unconfirmed,
)

_START = datetime(2026, 12, 25, 9, 0, tzinfo=UTC)
_USER = "usr_1"
_VERBS = ("fleet:view",)
_FEWER = ("chunk:control", "fleet:view")


class _Records:
    def __init__(self) -> None:
        self.rows: dict[str, SignInRecord] = {}

    def record(self, user_id: str) -> SignInRecord:
        return self.rows.get(user_id, SignInRecord(user_id=user_id))

    def confirm(self, user_id: str, *, at: datetime, role: str, verbs: tuple[str, ...] | None) -> None:
        self.rows[user_id] = replace(self.record(user_id), confirmed_at=at, role=role, verbs=verbs)

    def refuse(self, user_id: str, *, at: datetime) -> None:
        self.rows[user_id] = replace(self.record(user_id), refused_at=at)


class _Hub:
    """Answers each ask with ``answer`` and counts them."""

    def __init__(self, answer: Confirmed | Unconfirmed = Confirmed("guest", _VERBS)) -> None:
        self.answer = answer
        self.asks = 0

    def confirm(self, user_id: str) -> Confirmed | Unconfirmed:
        self.asks += 1
        return self.answer


class _Timers:
    """The timers an outage's re-tests wait on, which run as the test moves the clock past them."""

    def __init__(self) -> None:
        self.waiting: list[tuple[timedelta, Callable[[], None]]] = []

    def later(self, delay: timedelta, task: Callable[[], None]) -> None:
        self.waiting.append((delay, task))

    def advance(self, clock: FixedClock, by: timedelta) -> None:
        """Move ``clock`` on ``by``, stopping at each timer on the way to run it."""
        while self.waiting:
            index = min(range(len(self.waiting)), key=lambda i: self.waiting[i][0])
            step, task = self.waiting[index]
            if step > by:
                break
            del self.waiting[index]
            self._pass(clock, step)
            by -= step
            task()
        self._pass(clock, by)

    def _pass(self, clock: FixedClock, by: timedelta) -> None:
        clock.advance(by)
        self.waiting = [(delay - by, task) for delay, task in self.waiting]


class _Behind(_Timers):
    """Holds each ask behind the page until the test runs it."""

    def __init__(self) -> None:
        super().__init__()
        self.tasks: list[Callable[[], None]] = []

    def submit(self, task: Callable[[], None]) -> None:
        self.tasks.append(task)

    def run(self) -> None:
        tasks, self.tasks = self.tasks, []
        for task in tasks:
            task()


class _Answers:
    """When the host's latest report was answered, as the test sets it."""

    def __init__(self) -> None:
        self.at: datetime | None = None

    def answered_at(self) -> datetime | None:
        return self.at


class _Host:
    def __init__(self, hub: _Hub | None = None) -> None:
        self.clock = FixedClock(_START)
        self.records = _Records()
        self.hub = hub or _Hub()
        self.behind = _Behind()
        self.answers = _Answers()
        self.checks = SignInChecks(self.records, self.hub, self.clock, self.behind, self.answers)

    def sign_in(self) -> datetime:
        """A sign-in now, which counts as a confirmation; answers when its session began."""
        self.checks.signed_in(_USER, role="guest", verbs=_VERBS)
        return self.clock.now()

    def later(self, by: timedelta) -> None:
        self.behind.advance(self.clock, by)


def test_a_session_under_ten_minutes_since_its_sign_in_is_served_without_asking() -> None:
    host = _Host()
    issued = host.sign_in()
    host.later(FRESH - timedelta(seconds=1))
    assert host.checks.judge(_USER, issued) == Held("guest", _VERBS)
    assert (host.hub.asks, host.behind.tasks) == (0, [])


def test_between_ten_and_fifteen_minutes_a_burst_is_served_and_asks_once_behind_the_page() -> None:
    host = _Host(_Hub(Confirmed("contributor", _FEWER)))
    issued = host.sign_in()
    host.later(FRESH)
    for _ in range(5):
        assert host.checks.judge(_USER, issued) == Held("guest", _VERBS)
    assert len(host.behind.tasks) == 1
    host.behind.run()
    assert host.hub.asks == 1
    assert host.checks.judge(_USER, issued) == Held("contributor", _FEWER)


def test_from_fifteen_minutes_the_hub_is_asked_first_and_its_verbs_take_effect_at_once() -> None:
    host = _Host(_Hub(Confirmed("contributor", _FEWER)))
    issued = host.sign_in()
    host.later(ASK_FIRST)
    assert host.checks.judge(_USER, issued) == Held("contributor", _FEWER)
    assert host.hub.asks == 1
    assert host.records.record(_USER).confirmed_at == host.clock.now()


def test_nothing_recorded_asks_first_and_without_an_answer_serves_nothing() -> None:
    host = _Host(_Hub(Unconfirmed.NO_ANSWER))
    assert host.checks.judge(_USER, _START) is Standing.UNCONFIRMED
    assert host.hub.asks == 1


def test_sign_in_ended_ends_every_session_the_person_began_before_it_for_good() -> None:
    host = _Host(_Hub(Unconfirmed.SIGN_IN_ENDED))
    issued = host.sign_in()
    host.later(ASK_FIRST)
    assert host.checks.judge(_USER, issued) is Standing.ENDED
    host.hub.answer = Confirmed("guest", _VERBS)
    host.later(timedelta(minutes=1))
    renewed = host.sign_in()
    assert host.checks.judge(_USER, issued) is Standing.ENDED
    assert host.checks.judge(_USER, renewed) == Held("guest", _VERBS)


@pytest.mark.parametrize("person", [_USER, "usr_2"])
def test_a_refused_credential_ends_every_session_on_the_host_with_no_grace(person: str) -> None:
    host = _Host(_Hub(Unconfirmed.CREDENTIAL_REFUSED))
    issued = host.sign_in()
    host.checks.signed_in("usr_2", role="guest", verbs=_VERBS)
    host.later(ASK_FIRST)
    assert host.checks.judge(_USER, issued) is Standing.ENDED
    assert host.records.record(EVERYONE).refused_at == host.clock.now()
    assert host.checks.judge(person, issued) is Standing.ENDED


def test_a_hub_without_the_route_leaves_the_session_as_issued() -> None:
    host = _Host(_Hub(Unconfirmed.NO_ROUTE))
    issued = host.sign_in()
    host.later(ASK_FIRST)
    assert host.checks.judge(_USER, issued) is Standing.AS_ISSUED
    host.later(GRACE * 2)
    assert host.checks.judge(_USER, issued) is Standing.AS_ISSUED


def test_a_session_minted_before_sessions_kept_an_id_is_never_asked_about() -> None:
    host = _Host(_Hub(Unconfirmed.SIGN_IN_ENDED))
    assert host.checks.judge(None, _START) is Standing.AS_ISSUED
    assert host.hub.asks == 0


def test_a_host_without_a_credential_serves_sessions_as_issued() -> None:
    host = _Host(_Hub(Unconfirmed.NO_CREDENTIAL))
    assert host.checks.judge(_USER, _START) is Standing.AS_ISSUED


def test_without_an_answer_the_last_verbs_serve_until_an_hour_after_the_last_confirmation() -> None:
    host = _Host(_Hub(Unconfirmed.NO_ANSWER))
    issued = host.sign_in()
    host.later(ASK_FIRST)
    assert host.checks.judge(_USER, issued) == Held("guest", _VERBS)
    host.later(GRACE - ASK_FIRST - timedelta(seconds=1))
    assert host.checks.judge(_USER, issued) == Held("guest", _VERBS)
    host.later(timedelta(seconds=1))
    assert host.checks.judge(_USER, issued) is Standing.UNCONFIRMED


def test_in_an_outage_later_requests_are_answered_at_once_and_the_hub_is_asked_every_thirty_seconds() -> None:
    host = _Host(_Hub(Unconfirmed.NO_ANSWER))
    issued = host.sign_in()
    host.later(ASK_FIRST)
    host.checks.judge(_USER, issued)
    assert host.hub.asks == 1
    for _ in range(5):
        assert host.checks.judge(_USER, issued) == Held("guest", _VERBS)
    assert (host.hub.asks, host.behind.tasks) == (1, [])
    for asks in range(2, 6):  # two minutes of steady traffic: never a request waits on the hub
        host.later(RETRY)
        assert host.hub.asks == asks
        assert host.checks.judge(_USER, issued) == Held("guest", _VERBS)
        assert host.checks.judge(_USER, issued) == Held("guest", _VERBS)
        assert (host.hub.asks, host.behind.tasks) == (asks, [])
    host.hub.answer = Confirmed("guest", _VERBS)
    host.later(RETRY)
    assert host.records.record(_USER).confirmed_at == host.clock.now()


def test_an_answered_host_report_ends_an_outage() -> None:
    host = _Host(_Hub(Unconfirmed.NO_ANSWER))
    issued = host.sign_in()
    host.later(ASK_FIRST)
    host.checks.judge(_USER, issued)
    host.hub.answer = Unconfirmed.SIGN_IN_ENDED
    host.later(timedelta(seconds=1))
    host.answers.at = host.clock.now()
    assert host.checks.judge(_USER, issued) is Standing.ENDED  # asked first, the outage over
    assert (host.hub.asks, host.behind.tasks) == (2, [])


@pytest.mark.parametrize("gap", [timedelta(seconds=61), timedelta(minutes=5), GRACE * 3])
def test_a_request_after_a_quiet_spell_in_an_outage_never_waits_on_the_hub(gap: timedelta) -> None:
    host = _Host(_Hub(Unconfirmed.NO_ANSWER))
    issued = host.sign_in()
    host.later(ASK_FIRST)
    host.checks.judge(_USER, issued)
    host.later(gap)
    asks = host.hub.asks
    host.checks.judge(_USER, issued)
    assert host.hub.asks == asks


@pytest.mark.parametrize("gap", [ASK_FIRST, GRACE * 3])
def test_with_the_hub_back_during_a_quiet_spell_the_next_request_is_judged_on_its_answer(gap: timedelta) -> None:
    host = _Host(_Hub(Unconfirmed.NO_ANSWER))
    issued = host.sign_in()
    host.later(ASK_FIRST)
    host.checks.judge(_USER, issued)
    host.hub.answer = Confirmed("guest", _VERBS)
    host.later(RETRY)
    assert (host.hub.asks, host.behind.waiting) == (2, [])  # the hub is back: no more re-tests
    host.hub.answer = Confirmed("contributor", _FEWER)
    host.later(gap)
    assert host.checks.judge(_USER, issued) == Held("contributor", _FEWER)
    assert host.hub.asks == 3


def test_a_second_outage_while_a_re_test_waits_keeps_one_timer_and_the_thirty_seconds() -> None:
    host = _Host(_Hub(Unconfirmed.NO_ANSWER))
    issued = host.sign_in()
    host.later(ASK_FIRST)
    host.checks.judge(_USER, issued)
    host.later(timedelta(seconds=20))
    host.answers.at = host.clock.now()
    host.checks.judge(_USER, issued)  # asked first, the outage over, and unanswered: a second outage
    assert (host.hub.asks, len(host.behind.waiting)) == (2, 1)
    host.later(RETRY - timedelta(seconds=1))
    assert host.hub.asks == 2
    host.later(timedelta(seconds=1))
    assert (host.hub.asks, len(host.behind.waiting)) == (3, 1)


def test_a_credential_lost_in_an_outage_leaves_sessions_as_issued() -> None:
    host = _Host(_Hub(Unconfirmed.NO_ANSWER))
    issued = host.sign_in()
    host.later(ASK_FIRST)
    host.checks.judge(_USER, issued)
    host.hub.answer = Unconfirmed.NO_CREDENTIAL
    host.later(GRACE)
    assert host.checks.judge(_USER, issued) is Standing.AS_ISSUED


def test_a_sign_in_ends_an_outage() -> None:
    host = _Host(_Hub(Unconfirmed.NO_ANSWER))
    issued = host.sign_in()
    host.later(ASK_FIRST)
    host.checks.judge(_USER, issued)
    host.hub.answer = Confirmed("contributor", _FEWER)
    host.checks.signed_in("usr_2", role="guest", verbs=_VERBS)
    assert host.checks.judge(_USER, issued) == Held("contributor", _FEWER)
    assert host.hub.asks == 2


def test_with_the_hub_back_in_time_the_session_goes_on() -> None:
    host = _Host(_Hub(Unconfirmed.NO_ANSWER))
    issued = host.sign_in()
    host.later(GRACE - timedelta(minutes=1))
    assert host.checks.judge(_USER, issued) == Held("guest", _VERBS)
    host.hub.answer = Confirmed("guest", _VERBS)
    host.later(RETRY)
    host.checks.judge(_USER, issued)
    host.behind.run()
    host.later(timedelta(minutes=5))
    assert host.checks.judge(_USER, issued) == Held("guest", _VERBS)


def test_the_hosts_timer_runs_its_task_after_the_delay() -> None:
    ran = threading.Event()
    ThreadBackground().later(timedelta(milliseconds=1), ran.set)
    assert ran.wait(5)


def test_requests_waiting_on_one_ask_share_it() -> None:
    """Concurrent requests that must ask first hold on the one ask in flight about their person."""
    release = threading.Event()
    entered = threading.Event()

    class _SlowHub(_Hub):
        def confirm(self, user_id: str) -> Confirmed | Unconfirmed:
            entered.set()
            release.wait(5)
            return super().confirm(user_id)

    host = _Host(_SlowHub(Confirmed("guest", _VERBS)))
    issued = host.sign_in()
    host.later(ASK_FIRST)
    results: list[object] = []
    first = threading.Thread(target=lambda: results.append(host.checks.judge(_USER, issued)))
    first.start()
    assert entered.wait(5)
    others = [threading.Thread(target=lambda: results.append(host.checks.judge(_USER, issued))) for _ in range(4)]
    for thread in others:
        thread.start()
    release.set()
    for thread in (first, *others):
        thread.join(5)
    assert host.hub.asks == 1
    assert results == [Held("guest", _VERBS)] * 5
