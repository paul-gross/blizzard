"""``blizzard runner clear-floor``: exactly one of ``--subscription`` and ``--runner``, each reaching its own route
with who cleared it, and the refusals mapped to a message naming what to do instead."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime

import httpx2
import pytest
from click.testing import Result

from tests.support.worker_http import Bound, bind_transport
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.runner.cli import runner as runner_group
from winter_fleet.runner.throttle.floor import RunnerFloorClearRefused
from winter_fleet.runner.throttle.floor_clear import RunnerFloorClearService, SubscriptionFloorClearService
from winter_fleet.runner.throttle.usage_limits import FloorClear
from winter_fleet.wire.floor import RUNNER_SPENDS_SUBSCRIPTION
from winter_fleet.wire.runner_settings import SUBSCRIPTION_UNKNOWN

_NOW = datetime(2026, 10, 22, 12, 0, 0, tzinfo=UTC)
_RUNNERS: list[dict[str, object]] = [
    {"runner_id": "rn_a", "name": "alpha", "state": "serving", "served": True, "halted_reasons": []}
]
_CLEARED = {"slug": None, "cleared_at": "2026-10-22T12:00:00+00:00", "by": "operator"}

Calls = list[tuple[str, dict[str, object]]]


def _host(answer: Callable[[httpx2.Request], httpx2.Response]) -> tuple[Bound, Calls]:
    """A carrier whose every request reaches a mock host of runner ``alpha``, which answers its floor clears with
    ``answer``."""
    calls: Calls = []

    def route(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/api/host/runners":
            return httpx2.Response(200, json={"items": _RUNNERS})
        calls.append((request.url.path, json.loads(request.content or b"{}")))
        return answer(request)

    return bind_transport(route), calls


def _clear_floor(bound: Bound, *arguments: str) -> Result:
    return bound.runner.invoke(runner_group, ["clear-floor", "--runner-url", "http://host", *arguments])


@pytest.mark.parametrize("targets", [[], ["--subscription", "team-plan", "--runner", "alpha"]])
def test_clear_floor_takes_exactly_one_target(targets: list[str]) -> None:
    bound, calls = _host(lambda _request: httpx2.Response(200, json=_CLEARED))

    result = _clear_floor(bound, *targets)

    assert result.exit_code == 2, result.output
    assert "exactly one of --subscription and --runner" in result.output
    assert calls == []


def test_a_subscription_clear_reaches_the_host_as_the_operator() -> None:
    bound, calls = _host(lambda _request: httpx2.Response(200, json=_CLEARED))

    result = _clear_floor(bound, "--subscription", "team-plan")

    assert result.exit_code == 0, result.output
    assert calls == [("/api/host/subscriptions/team-plan/floor/clear", {"by": "operator"})]
    assert "subscription team-plan" in result.output


def test_a_runner_clear_reaches_that_runner_with_who_cleared_it() -> None:
    bound, calls = _host(lambda _request: httpx2.Response(200, json=_CLEARED))

    result = _clear_floor(bound, "--runner", "alpha", "--by", "alice")

    assert result.exit_code == 0, result.output
    assert calls == [("/runners/rn_a/api/runner/floor/clear", {"by": "alice"})]


def test_an_undeclared_subscription_is_named() -> None:
    bound, _ = _host(
        lambda _request: httpx2.Response(
            404, json={"type": SUBSCRIPTION_UNKNOWN, "detail": "no subscription nobody on this host"}
        )
    )

    result = _clear_floor(bound, "--subscription", "nobody")

    assert result.exit_code == 1, result.output
    assert "declares no subscription 'nobody'" in result.output


def test_a_runner_spending_a_subscription_is_refused_naming_the_subscription_to_clear() -> None:
    bound, _ = _host(
        lambda _request: httpx2.Response(
            409,
            json={"type": RUNNER_SPENDS_SUBSCRIPTION, "detail": {"slug": "team-plan", "message": "spends team-plan"}},
        ),
    )

    result = _clear_floor(bound, "--runner", "alpha")

    assert result.exit_code == 1, result.output
    assert "clear-floor --subscription team-plan" in result.output


@pytest.mark.parametrize(
    ("argv", "status", "detail"),
    [
        (("--subscription", "nobody"), 404, "no subscription nobody on this host"),
        (("--runner", "alpha"), 409, {"slug": "team-plan", "message": "spends team-plan"}),
    ],
)
def test_an_untyped_refusal_is_shown_in_the_hosts_own_words(argv: tuple[str, str], status: int, detail: object) -> None:
    bound, _ = _host(lambda _request: httpx2.Response(status, json={"detail": detail}))

    result = _clear_floor(bound, *argv)

    assert result.exit_code == 1, result.output
    assert "declares no subscription" not in result.output
    assert "--subscription team-plan" not in result.output
    assert result.output.startswith("Error: clear-floor: ")


class _RunnerClears:
    def __init__(self) -> None:
        self.clears: list[FloorClear] = []

    def record_floor_clear(self, clear: FloorClear) -> None:
        self.clears.append(clear)


class _SubscriptionClears:
    def __init__(self) -> None:
        self.clears: list[tuple[str, FloorClear]] = []

    def record_floor_clear(self, slug: str, clear: FloorClear) -> None:
        self.clears.append((slug, clear))


def test_a_runner_spending_a_subscription_records_no_clear_of_its_own() -> None:
    store = _RunnerClears()
    service = RunnerFloorClearService(store, "team-plan", FixedClock(_NOW))

    with pytest.raises(RunnerFloorClearRefused) as refused:
        service.clear(by="operator")

    assert refused.value.slug == "team-plan"
    assert store.clears == []


def test_a_clear_is_recorded_at_the_clock_s_now() -> None:
    runner_store, host_store = _RunnerClears(), _SubscriptionClears()

    RunnerFloorClearService(runner_store, None, FixedClock(_NOW)).clear(by="bob")
    SubscriptionFloorClearService(host_store, FixedClock(_NOW)).clear("team-plan", by="alice")

    assert runner_store.clears == [FloorClear(_NOW, "bob")]
    assert host_store.clears == [("team-plan", FloorClear(_NOW, "alice"))]
