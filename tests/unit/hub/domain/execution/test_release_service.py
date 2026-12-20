"""ReleaseService (unit tier) — the holder's own release, decided under the chunk's lock and
written as one ``route.released`` fact carrying its cause and reason.

A fake stands in for the store — only ``route_of``/``load_facts`` in the locked unit and
``record_route_released`` are live; every other seam raises loudly if called."""

from __future__ import annotations

from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest

from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.tokens import TokenHash
from winter_fleet.hub.domain.chunk.model import (
    Chunk,
    ChunkFacts,
    DecisionFact,
    EpochOwnerFact,
    EscalationFact,
    PauseFact,
    QuestionFact,
    RouteCreatedFact,
    RouteReleaseCause,
    RouteTokenMintedFact,
)
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.route import IWriteChunkRouteRepository
from winter_fleet.hub.domain.execution.auth.route import ROUTE_TOKEN_ENFORCE, ROUTE_TOKEN_WARN
from winter_fleet.hub.domain.execution.release import ReleaseRefusalKind, ReleaseRefused, ReleaseService
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions, LockedTransaction, Transaction
from winter_fleet.hub.domain.runners.route import Route

_T0 = datetime(2026, 1, 1, tzinfo=UTC)
_CHUNK = Chunk(chunk_id="chk_1", graph_id="gr_1", work_refs=[], minted_at=_T0)
_TOKEN = "route-token"
_ROUTE = Route(chunk_id="chk_1", runner_id="rn_1", workspace_id="ws_1", environment_ids=["env_1"], created_at=_T0)
_FACTS = ChunkFacts(
    minted=True,
    promoted=True,
    routes_created=[RouteCreatedFact(created_at=_T0, seq=1)],
    route_tokens_minted=[RouteTokenMintedFact(token_hash=TokenHash(_TOKEN).hex, minted_at=_T0, seq=2)],
    epoch_owners=[EpochOwnerFact(epoch=1, runner_id="rn_1")],
)


class _FakeUnit:
    def __init__(self, locked_ids: list[list[str]]) -> None:
        self._locked_ids = locked_ids

    def lock_chunks(self, chunk_ids: Sequence[str]) -> LockedTransaction:
        self._locked_ids.append(list(chunk_ids))
        return cast(LockedTransaction, object())


@dataclass
class _FakeTransactions:
    locked_ids: list[list[str]] = field(default_factory=list[list[str]])

    @contextmanager
    def begin(self) -> Generator[Transaction]:
        yield cast(Transaction, _FakeUnit(self.locked_ids))


@dataclass
class _FakeFacts:
    loaded: ChunkFacts

    def load_facts(self, chunk_id: str, *, transaction: Transaction | None = None) -> ChunkFacts:
        return self.loaded

    def __getattr__(self, name: str) -> Any:
        raise NotImplementedError(f"ReleaseService should not touch facts.{name!r}")


@dataclass
class _FakeRouteRepo:
    route: Route | None = None
    released: list[tuple[str, datetime, RouteReleaseCause | None, str | None]] = field(
        default_factory=list[tuple[str, datetime, RouteReleaseCause | None, str | None]]
    )

    def route_of(self, chunk_id: str, *, transaction: Transaction | None = None) -> Route | None:
        return self.route

    def record_route_released(
        self,
        chunk_id: str,
        *,
        at: datetime,
        cause: RouteReleaseCause,
        reason: str | None = None,
        transaction: LockedTransaction,
    ) -> int:
        self.released.append((chunk_id, at, cause, reason))
        return 7

    def __getattr__(self, name: str) -> Any:
        raise NotImplementedError(f"ReleaseService should not touch {name!r}")


def _service(
    route: Route | None = _ROUTE, facts: ChunkFacts = _FACTS
) -> tuple[ReleaseService, _FakeRouteRepo, _FakeTransactions]:
    repo = _FakeRouteRepo(route)
    transactions = _FakeTransactions()
    service = ReleaseService(
        route=cast(IWriteChunkRouteRepository, repo),
        facts=cast(IReadChunkFactsRepository, _FakeFacts(facts)),
        transactions=cast(IHubTransactions, transactions),
        clock=FixedClock(instant=_T0),
    )
    return service, repo, transactions


def _release(service: ReleaseService, **overrides: Any) -> int:
    kwargs: dict[str, Any] = {
        "runner_id": "rn_1",
        "epoch": 1,
        "route_token": _TOKEN,
        "reason": "throttled",
        "route_token_mode": ROUTE_TOKEN_ENFORCE,
    }
    kwargs.update(overrides)
    return service.release(_CHUNK, **kwargs)


def test_an_admitted_release_writes_one_release_fact_with_its_reason_under_the_lock() -> None:
    service, repo, transactions = _service()

    released_id = _release(service)

    assert released_id == 7
    assert transactions.locked_ids == [["chk_1"]]
    assert repo.released == [("chk_1", _T0, RouteReleaseCause.RELEASE, "throttled")]


def test_the_reason_is_recorded_as_given() -> None:
    service, repo, _ = _service()

    _release(service, reason="anything-a-new-caller-says")

    assert repo.released[0][3] == "anything-a-new-caller-says"


def test_fenced_release_refuses_a_replacement_route_under_the_lock() -> None:
    service, repo, transactions = _service(route=replace(_ROUTE, route_id="replacement"))
    with pytest.raises(ReleaseRefused) as refused:
        _release(service, expected_route_id="observed")
    assert refused.value.kind is ReleaseRefusalKind.MOVED_ROUTE
    assert repo.released == []
    assert transactions.locked_ids == [["chk_1"]]


@pytest.mark.parametrize(
    ("overrides", "kind"),
    [
        ({"runner_id": "rn_2", "route_token_mode": ROUTE_TOKEN_WARN}, ReleaseRefusalKind.NOT_HOLDER),
        ({"epoch": 0}, ReleaseRefusalKind.STALE_EPOCH),
    ],
    ids=["not-holder", "stale"],
)
def test_a_refused_release_writes_nothing(overrides: dict[str, Any], kind: ReleaseRefusalKind) -> None:
    service, repo, _ = _service()

    with pytest.raises(ReleaseRefused) as refused:
        _release(service, **overrides)

    assert refused.value.kind is kind
    assert repo.released == []


@pytest.mark.parametrize(
    "change",
    ["none", "holder", "missing", "route", "workspace", "occupancy", "epoch", "pause", "gate", "resolved-gate"],
)
def test_active_dormant_rechecks_locked_observation(change: str) -> None:
    route: Route | None = replace(_ROUTE, route_id="route_1")
    facts = _FACTS
    args: dict[str, Any] = {
        "runner_id": "rn_1",
        "epoch": 1,
        "route_id": "route_1",
        "workspace_id": "ws_1",
        "environment_ids": ["env_1"],
    }
    if change == "holder":
        args["runner_id"] = "rn_2"
    elif change == "missing":
        route = None
    elif change == "route":
        route = replace(route, route_id="replacement")
    elif change == "workspace":
        route = replace(route, workspace_id="replacement")
    elif change == "occupancy":
        route = replace(route, environment_ids=["replacement"])
    elif change == "epoch":
        args["epoch"] = 0
    elif change == "pause":
        facts = replace(facts, pauses=[PauseFact(paused=True, set_at=_T0, set_by="op")])
    elif change in ("gate", "resolved-gate"):
        facts = replace(facts, decisions=[DecisionFact("d", _T0, resolved=change == "resolved-gate")])
    service, repo, transactions = _service(route=route, facts=facts)
    if change == "none":
        assert service.release_active_dormant(_CHUNK, **args) == 7
        assert repo.released == [("chk_1", _T0, RouteReleaseCause.RELEASE, "active-dormant")]
    else:
        with pytest.raises(ReleaseRefused):
            service.release_active_dormant(_CHUNK, **args)
        assert not repo.released
    assert transactions.locked_ids == [["chk_1"]]


def test_a_mismatched_route_token_is_refused_under_enforce() -> None:
    service, repo, _ = _service()

    with pytest.raises(ReleaseRefused) as refused:
        _release(service, route_token="not-the-token")

    assert refused.value.kind is ReleaseRefusalKind.NOT_HOLDER
    assert repo.released == []


def test_a_mismatched_route_token_only_logs_under_warn() -> None:
    service, repo, _ = _service()

    _release(service, route_token="not-the-token", route_token_mode=ROUTE_TOKEN_WARN)

    assert [cause for _, _, cause, _ in repo.released] == [RouteReleaseCause.RELEASE]


@pytest.mark.parametrize(
    "stale", ["none", "route-id", "route-set", "token", "epoch", "complete", "gate", "resolved-gate"]
)
def test_incomplete_release_rechecks_route_under_lock(stale: str) -> None:
    route = replace(_ROUTE, route_id="route_1", environment_ids=["env_1", "env_2"])
    facts = replace(_FACTS, escalations=[EscalationFact(epoch=1, recorded_at=_T0 + timedelta(seconds=1))])
    if stale in ("gate", "resolved-gate"):
        facts = replace(facts, decisions=[DecisionFact("d", _T0, resolved=stale == "resolved-gate")])
    service, repo, transactions = _service(route=route, facts=facts)
    args: dict[str, Any] = {
        "runner_id": "rn_1",
        "epoch": 1,
        "route_token": _TOKEN,
        "route_id": "route_1",
        "workspace_id": "ws_1",
        "environment_ids": ["env_1", "env_2"],
        "local_environment_ids": ["env_1"],
        "local_workspace_ids": ["ws_1"],
    }
    if stale == "route-id":
        args["route_id"] = "route_old"
    elif stale == "route-set":
        args["environment_ids"] = ["env_1", "env_old"]
    elif stale == "token":
        args["route_token"] = "bad"
    elif stale == "epoch":
        args["epoch"] = 0
    elif stale == "complete":
        args["local_environment_ids"] = ["env_1", "env_2"]
    if stale == "none":
        assert service.release_incomplete_binding(_CHUNK, **args) == 7
        assert len(repo.released) == 1
    else:
        with pytest.raises(ReleaseRefused):
            service.release_incomplete_binding(_CHUNK, **args)
        assert repo.released == []
    assert transactions.locked_ids == [["chk_1"]]


@pytest.mark.parametrize("holding", ["pause", "question"])
def test_incomplete_release_does_not_override_other_human_holds(holding: str) -> None:
    facts = replace(
        _FACTS,
        pauses=[PauseFact(paused=True, set_at=_T0, set_by="op")] if holding == "pause" else [],
        questions=[QuestionFact("q1", _T0)] if holding == "question" else [],
    )
    service, repo, _ = _service(route=replace(_ROUTE, route_id="route_1"), facts=facts)
    with pytest.raises(ReleaseRefused):
        service.release_incomplete_binding(
            _CHUNK,
            runner_id="rn_1",
            epoch=1,
            route_token=_TOKEN,
            route_id="route_1",
            workspace_id="ws_1",
            environment_ids=["env_1"],
            local_environment_ids=[],
            local_workspace_ids=[],
        )
    assert repo.released == []


@pytest.mark.parametrize("variant", ["active-dormant", "incomplete-binding"])
@pytest.mark.parametrize("paused", [False, True])
def test_escalated_recovery_respects_open_pause_and_active_dormant_status(variant: str, paused: bool) -> None:
    facts = replace(
        _FACTS,
        escalations=[EscalationFact(epoch=1, recorded_at=_T0 + timedelta(seconds=1))],
        pauses=[PauseFact(paused=True, set_at=_T0, set_by="op")] if paused else [],
    )
    service, repo, _ = _service(route=replace(_ROUTE, route_id="route_1"), facts=facts)
    args: dict[str, Any] = {
        "runner_id": "rn_1",
        "epoch": 1,
        "route_id": "route_1",
        "workspace_id": "ws_1",
        "environment_ids": ["env_1"],
    }
    if variant == "incomplete-binding" and not paused:
        assert (
            service.release_incomplete_binding(
                _CHUNK, **args, route_token=_TOKEN, local_environment_ids=[], local_workspace_ids=[]
            )
            == 7
        )
        assert repo.released == [("chk_1", _T0, RouteReleaseCause.RELEASE, "incomplete-binding")]
    else:
        with pytest.raises(ReleaseRefused) as refused:
            if variant == "active-dormant":
                service.release_active_dormant(_CHUNK, **args)
            else:
                service.release_incomplete_binding(
                    _CHUNK, **args, route_token=_TOKEN, local_environment_ids=[], local_workspace_ids=[]
                )
        assert refused.value.kind is ReleaseRefusalKind.NOT_RUNNING
        assert repo.released == []


def test_incomplete_release_accepts_matching_environments_in_a_different_local_workspace() -> None:
    facts = replace(_FACTS, escalations=[EscalationFact(epoch=1, recorded_at=_T0 + timedelta(seconds=1))])
    service, repo, _ = _service(route=replace(_ROUTE, route_id="route_1"), facts=facts)

    assert (
        service.release_incomplete_binding(
            _CHUNK,
            runner_id="rn_1",
            epoch=1,
            route_token=_TOKEN,
            route_id="route_1",
            workspace_id="ws_1",
            environment_ids=["env_1"],
            local_environment_ids=["env_1"],
            local_workspace_ids=["other_workspace"],
        )
        == 7
    )
    assert repo.released == [("chk_1", _T0, RouteReleaseCause.RELEASE, "incomplete-binding")]


@pytest.mark.parametrize("variant", ["active-dormant", "incomplete-binding"])
@pytest.mark.parametrize("bad_token", [False, True])
def test_recovery_overlap_refusal_writes_nothing(variant: str, bad_token: bool) -> None:
    facts = replace(_FACTS, pauses=[PauseFact(paused=True, set_at=_T0, set_by="op")])
    service, repo, _ = _service(route=replace(_ROUTE, route_id="current"), facts=facts)
    args: dict[str, Any] = {
        "runner_id": "rn_1",
        "epoch": 0,
        "route_id": "old",
        "workspace_id": "ws_1",
        "environment_ids": ["env_1"],
    }
    with pytest.raises(ReleaseRefused) as refused:
        if variant == "active-dormant":
            service.release_active_dormant(_CHUNK, **args)
        else:
            service.release_incomplete_binding(
                _CHUNK,
                **args,
                route_token="bad" if bad_token else _TOKEN,
                local_environment_ids=[],
                local_workspace_ids=[],
            )
    expected = (
        ReleaseRefusalKind.NOT_HOLDER
        if variant == "incomplete-binding" and bad_token
        else ReleaseRefusalKind.NOT_RUNNING
    )
    assert refused.value.kind is expected
    assert repo.released == []
