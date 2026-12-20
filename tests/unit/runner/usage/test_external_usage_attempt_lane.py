"""``ExternalUsageAttemptLane`` — which lane the host's sampling pass records an attempt on (unit tier): a registered
host's own lane, else its first registered runner's attempt handle with the fact announced, else nowhere."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pytest
from structlog.testing import capture_logs

from tests.support.fake_runner_transactions import FakeRunnerTransactions
from winter_fleet.runner.events.broker import EventBroker, RunnerEventPublisher
from winter_fleet.runner.events.publisher import IRunnerEventPublisher
from winter_fleet.runner.hub.host_registration import HostRegistrationHolder
from winter_fleet.runner.hub.identity import RunnerIdentity, RunnerIdentityHolder
from winter_fleet.runner.usage.external_usage_sample import ExternalUsageAttemptLane

_AT = datetime(2026, 8, 1, 12, 0, tzinfo=UTC)
_KIND = "external_subscription_usage.sampled"
_ATTEMPT: dict[str, Any] = {
    "slug": "anthropic",
    "sampled_at": _AT,
    "payload": "{}",
    "report_kind": _KIND,
    "report_payload": "{}",
    "miss_reason": None,
}


class _RecordedWrites:
    """A lane write that remembers each attempt it was handed, answering ``seq`` for the buffered report."""

    def __init__(self, seq: int | None = 7) -> None:
        self.seq = seq
        self.attempts: list[dict[str, Any]] = []

    def record_external_usage_attempt(self, **attempt: Any) -> int | None:
        self.attempts.append(attempt)
        return self.seq


class _HostWrites(_RecordedWrites):
    """The host's attempt-row and lane-report writes, each remembering the unit it joined; an attempt is the sample
    and the report it composes, joined back into the shape the lane was handed."""

    def __init__(self) -> None:
        super().__init__()
        self.units: list[object] = []
        self._sample: dict[str, Any] = {}

    def record_attempt_sample(self, *, transaction: object = None, **sample: Any) -> None:
        self.units.append(transaction)
        self._sample = sample

    def enqueue_host_report(self, *, kind: str, payload: str, created_at: datetime, transaction: object = None) -> int:
        self.units.append(transaction)
        assert created_at == self._sample["sampled_at"]
        self.attempts.append({**self._sample, "report_kind": kind, "report_payload": payload})
        return self.seq or 0


@dataclass
class _Runner:
    runner_id: str
    identity: RunnerIdentityHolder
    events: IRunnerEventPublisher | None
    external_usage_attempts: _RecordedWrites = field(default_factory=_RecordedWrites)


@dataclass(frozen=True)
class _Attempts:
    """Each runner's attempt handle, by its id."""

    runners: list[_Runner]

    def of(self, runner_id: str) -> _RecordedWrites | None:
        return next((r.external_usage_attempts for r in self.runners if r.runner_id == runner_id), None)


@dataclass(frozen=True)
class _Events:
    """Each runner's event publisher, by its id."""

    runners: list[_Runner]

    def of(self, runner_id: str) -> IRunnerEventPublisher | None:
        return next((r.events for r in self.runners if r.runner_id == runner_id), None)


def _runner(runner_id: str, broker: EventBroker, *, registered: bool) -> _Runner:
    identity = RunnerIdentity(runner_id, runner_id, _AT) if registered else None
    return _Runner(runner_id, RunnerIdentityHolder(identity), RunnerEventPublisher.over(broker, runner_id))


def _lane(
    host_lane: _HostWrites,
    runners: list[_Runner],
    *,
    registered: bool,
    transactions: FakeRunnerTransactions | None = None,
) -> ExternalUsageAttemptLane:
    return ExternalUsageAttemptLane(
        host_lane,
        lambda: runners,
        samples=host_lane,
        transactions=transactions or FakeRunnerTransactions(),
        attempts=_Attempts(runners),
        events=_Events(runners),
        registration=HostRegistrationHolder.for_host(registered=registered),
    )


def _announced(broker: EventBroker) -> list[dict[str, Any]]:
    return [json.loads(event.data) for event in broker.snapshot() if event.type == "fact-changed"]


def test_a_registered_hosts_attempt_rides_its_own_lane_and_no_runners() -> None:
    broker = EventBroker()
    host_lane = _HostWrites()
    runner = _runner("rn_a", broker, registered=True)
    _lane(host_lane, [runner], registered=True).record(**_ATTEMPT)
    assert host_lane.attempts == [_ATTEMPT]
    assert runner.external_usage_attempts.attempts == []
    assert _announced(broker) == []


def test_a_registered_hosts_attempt_row_and_report_share_one_unit() -> None:
    host_lane = _HostWrites()
    transactions = FakeRunnerTransactions()
    _lane(host_lane, [], registered=True, transactions=transactions).record(**_ATTEMPT)
    assert len(transactions.units) == 1
    assert host_lane.units == [transactions.units[0], transactions.units[0]]
    assert not transactions.units[0].open


def test_an_unregistered_hosts_attempt_rides_its_first_registered_runners_handle_and_is_announced() -> None:
    broker = EventBroker()
    host_lane = _HostWrites()
    unregistered = _runner("rn_a", broker, registered=False)
    first = _runner("rn_b", broker, registered=True)
    later = _runner("rn_c", broker, registered=True)
    _lane(host_lane, [unregistered, first, later], registered=False).record(**_ATTEMPT)
    assert host_lane.attempts == []
    assert unregistered.external_usage_attempts.attempts == later.external_usage_attempts.attempts == []
    assert first.external_usage_attempts.attempts == [_ATTEMPT]
    assert [(frame["kind"], frame["seq"], frame["runner_id"]) for frame in _announced(broker)] == [(_KIND, 7, "rn_b")]


def test_an_attempt_buffering_no_report_is_recorded_unannounced() -> None:
    broker = EventBroker()
    runner = _runner("rn_a", broker, registered=True)
    runner.external_usage_attempts.seq = None
    _lane(_HostWrites(), [runner], registered=False).record(**_ATTEMPT)
    assert runner.external_usage_attempts.attempts == [_ATTEMPT]
    assert _announced(broker) == []


def test_an_unregistered_hosts_attempt_with_no_registered_runner_is_dropped_with_a_warning() -> None:
    broker = EventBroker()
    host_lane = _HostWrites()
    runner = _runner("rn_a", broker, registered=False)
    with capture_logs() as logs:
        _lane(host_lane, [runner], registered=False).record(**_ATTEMPT)
    assert host_lane.attempts == runner.external_usage_attempts.attempts == []
    assert _announced(broker) == []
    assert [(log["event"], log["slug"]) for log in logs if log["log_level"] == "warning"] == [
        ("external usage attempt not recorded: no runner of the host has registered", "anthropic")
    ]


@pytest.mark.parametrize("registered", [True, False])
def test_a_sampled_report_carries_its_fingerprint_on_either_lane(registered: bool) -> None:
    fingerprint = "f05e1230b42f14d780ad0163ce25930fbbe10094291dc02d2131e5fe30b56ee7"
    report = json.dumps({"slug": "anthropic", "windows": [], "fingerprint": fingerprint})
    attempt: dict[str, Any] = {**_ATTEMPT, "payload": report, "report_payload": report}
    broker = EventBroker()
    host_lane = _HostWrites()
    runner = _runner("rn_a", broker, registered=True)
    _lane(host_lane, [runner], registered=registered).record(**attempt)
    written = host_lane.attempts if registered else runner.external_usage_attempts.attempts
    assert [json.loads(a["report_payload"])["fingerprint"] for a in written] == [fingerprint]
