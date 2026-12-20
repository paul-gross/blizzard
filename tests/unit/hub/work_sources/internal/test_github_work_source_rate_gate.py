"""The GitHub work source's forge calls pass its forge key's shared rate budget at ``sweeping``."""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx2
import pytest

from tests.support.forge_auth import token_authorization
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.hub.domain.chunk.model import WorkRef
from winter_fleet.hub.domain.chunk.ports.work_sources import WorkAnnotateError, WorkCloseError, WorkItemGoneError
from winter_fleet.hub.domain.chunk.status_marker import WorkStatusMarker
from winter_fleet.hub.domain.config.credential_naming import CredentialId
from winter_fleet.hub.domain.config.forges import DEFAULT_RATE_RESERVE, ConfiguredForge, ForgeFields, ForgeId
from winter_fleet.hub.domain.config.work_sources import ConfiguredWorkSource, WorkSourceFields, WorkSourceId
from winter_fleet.hub.forge.budget import BudgetKey, BudgetReading, ForgeBudgetLow, ForgeBudgets, ForgePriority
from winter_fleet.hub.forge.rates import rate_dialect
from winter_fleet.hub.work_sources.internal.client import WorkSourceClient
from winter_fleet.hub.work_sources.internal.factory import WorkSourceEntry
from winter_fleet.hub.work_sources.internal.github_work_source import GitHubWorkSource
from winter_fleet.hub.work_sources.source import WorkSourceError

_NOW = datetime(2026, 10, 1, 12, tzinfo=UTC)
_RESET = _NOW + timedelta(minutes=10)
_FORGE = ForgeId("frg_example")
_KEY = BudgetKey(_FORGE, "secret/gh")
_POINTER = WorkRef(source="widget", ref="12")


def _issue(request: httpx2.Request, headers: dict[str, str] | None = None) -> httpx2.Response:
    if request.url.path.endswith("/graphql"):
        return httpx2.Response(200, json={"data": {"repository": {"i12": {"title": "t"}}}}, headers=headers)
    return httpx2.Response(200, json=[], headers=headers)


def _rate(remaining: int, *, limit: int = 100) -> dict[str, str]:
    return {
        "X-RateLimit-Limit": str(limit),
        "X-RateLimit-Remaining": str(remaining),
        "X-RateLimit-Reset": str(int(_RESET.timestamp())),
    }


def _reading(headers: dict[str, str]) -> BudgetReading:
    reading = rate_dialect("github").reading(headers, _NOW)
    assert reading is not None
    return reading


class _World:
    def __init__(self, answer: Callable[[httpx2.Request], httpx2.Response] | None = None) -> None:
        self.clock = FixedClock(_NOW)
        self.budgets = ForgeBudgets(clock=self.clock, dialects=rate_dialect, reserve_for=lambda _: DEFAULT_RATE_RESERVE)
        self.requests: list[httpx2.Request] = []
        self._answer = answer or _issue

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        return self._answer(request)

    def source(self, authority: str | None = _KEY.authority) -> GitHubWorkSource:
        gate = self.budgets.sweeping(_FORGE, authority, "github")
        client = httpx2.Client(transport=httpx2.MockTransport(self._handle))
        return GitHubWorkSource(
            client,
            api_base="http://forge",
            auth=httpx2.Auth(),
            source_id="widget",
            slug="widget",
            repo="acme/widget",
            web_base="x",
            gate=gate,
        )


def _batch(source: GitHubWorkSource) -> object:
    """``fetch_many`` answers a per-pointer error rather than raising it; surfaced here so it joins the table."""
    outcome = source.fetch_many([_POINTER], include_comments=False)[_POINTER]
    if isinstance(outcome, WorkSourceError):
        raise outcome
    return outcome


def _calls(source: GitHubWorkSource) -> list[tuple[Callable[[], object], type[Exception]]]:
    return [
        (lambda: source.fetch(_POINTER), WorkSourceError),
        (lambda: _batch(source), WorkSourceError),
        (lambda: source.set_status(_POINTER, WorkStatusMarker.INGESTED), WorkAnnotateError),
        (lambda: source.clear_status(_POINTER), WorkAnnotateError),
        (source.marked_refs, WorkAnnotateError),
        (lambda: source.close(_POINTER, trace=None), WorkCloseError),
    ]


def test_every_call_is_turned_away_below_sweeping_s_threshold_with_no_request() -> None:
    world = _World()
    world.budgets.learn(_KEY, _reading(_rate(40)))
    for call, error in _calls(world.source()):
        with pytest.raises(error) as raised:
            call()
        assert getattr(raised.value, "retry_after", None) == _RESET
    assert world.requests == []


def test_a_call_goes_out_above_sweeping_s_threshold_and_teaches_the_budget() -> None:
    world = _World(lambda request: _issue(request, _rate(41)))
    world.budgets.learn(_KEY, _reading(_rate(41)))
    world.source().fetch(_POINTER)
    assert len(world.requests) == 1
    assert [reading.remaining for reading in world.budgets.readings(_KEY)] == [41]


def test_a_forge_rate_refusal_sets_retry_after_and_spends_the_shared_budget() -> None:
    world = _World(lambda _request: httpx2.Response(403, json={"message": "API rate limit exceeded"}, headers=_rate(0)))
    for call, error in _calls(world.source()):
        with pytest.raises(error) as raised:
            call()
        assert getattr(raised.value, "retry_after", None) == _RESET
    with pytest.raises(ForgeBudgetLow):
        world.budgets.admit(_KEY, ForgePriority.LANDING)


def _server_error(_request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(500, json={"message": "boom"})


def _forbidden_with_budget(_request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(403, json={"message": "Resource not accessible"}, headers=_rate(50))


def _unreachable(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ConnectError("unreachable", request=request)


@pytest.mark.parametrize(
    "answer",
    [
        _server_error,
        _forbidden_with_budget,
        _unreachable,
    ],
    ids=["server-error", "forbidden-with-budget", "unreachable"],
)
def test_every_other_failure_leaves_retry_after_unset(answer: Callable[[httpx2.Request], httpx2.Response]) -> None:
    world = _World(answer)
    for call, error in _calls(world.source()):
        with pytest.raises(error) as raised:
            call()
        assert getattr(raised.value, "retry_after", "missing") is None
    world.budgets.admit(_KEY, ForgePriority.LANDING)


def test_a_gone_item_leaves_retry_after_unset() -> None:
    world = _World(lambda _request: httpx2.Response(404))
    with pytest.raises(WorkItemGoneError) as raised:
        world.source().close(_POINTER, trace=None)
    assert raised.value.retry_after is None


def test_a_source_with_no_secret_spends_the_forge_s_anonymous_budget() -> None:
    world = _World()
    world.budgets.learn(BudgetKey(_FORGE, None), _reading(_rate(10)))
    with pytest.raises(WorkSourceError):
        world.source(authority=None).fetch(_POINTER)
    world.source(authority="secret/gh").fetch(_POINTER)
    assert len(world.requests) == 1


def _record() -> ConfiguredWorkSource:
    return ConfiguredWorkSource(
        work_source_id=WorkSourceId("wsrc_widget"),
        slug="widget",
        name="widget",
        fields=WorkSourceFields(
            provider="github",
            locator="acme/widget",
            forge_id=_FORGE,
            annotate=True,
            credential_id=CredentialId("cred_gh"),
        ),
        revision=1,
        created_at=_NOW,
        created_by="op",
    )


_CONFIGURED_FORGE = ConfiguredForge(
    forge_id=_FORGE,
    slug="example",
    name="example",
    kind="github",
    fields=ForgeFields("http://forge", None),
    revision=1,
    created_at=_NOW,
    created_by="op",
)


@pytest.mark.parametrize("secret", ["gh", None])
def test_the_factory_binds_each_source_to_its_forge_key_s_budget(secret: str | None) -> None:
    budgets = ForgeBudgets(clock=FixedClock(_NOW), dialects=rate_dialect, reserve_for=lambda _: DEFAULT_RATE_RESERVE)
    authorization = token_authorization(secret_name=secret) if secret is not None else None
    entry = WorkSourceEntry.of(_record(), _CONFIGURED_FORGE, authorization, budgets=budgets)
    assert entry.gate == budgets.sweeping(_FORGE, f"secret/{secret}" if secret is not None else None, "github")


@pytest.mark.parametrize("status", [200, 500])
def test_the_factory_s_adapter_teaches_the_budget_from_each_answer(status: int) -> None:
    budgets = ForgeBudgets(clock=FixedClock(_NOW), dialects=rate_dialect, reserve_for=lambda _: DEFAULT_RATE_RESERVE)
    entry = WorkSourceEntry.of(_record(), _CONFIGURED_FORGE, token_authorization(), budgets=budgets)
    answer = httpx2.MockTransport(lambda _request: httpx2.Response(status, json=[], headers=_rate(7)))
    source = entry.source(WorkSourceClient(transport=answer))
    with contextlib.suppress(WorkSourceError):
        source.fetch(_POINTER)
    assert [reading.remaining for reading in budgets.readings(_KEY)] == [7]


def test_the_factory_refuses_a_source_naming_no_secret() -> None:
    entry = WorkSourceEntry.of(_record(), _CONFIGURED_FORGE, None)
    with pytest.raises(WorkSourceError, match="names no secret"):
        entry.source(WorkSourceClient())
