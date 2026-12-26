"""DetachService (unit tier) — the operator-release write, facts only.

A fake stands in for the store — only ``route_of``/``record_route_released`` are
meaningfully implemented; every other seam raises loudly if called (``bzh:domain-core``).
"""

from __future__ import annotations

from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, cast

import pytest

from tests.support.acts import RecordedActs, person
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.hub.domain.chunk.model import Chunk, RouteReleaseCause
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.route import IWriteChunkRouteRepository
from winter_fleet.hub.domain.execution.detach import DetachService, NotRouted
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions, LockedTransaction, Transaction
from winter_fleet.hub.domain.runners.lifecycle_version import RunnerLifecycleVersion
from winter_fleet.hub.domain.runners.route import Route

_T0 = datetime(2026, 1, 1, tzinfo=UTC)
_CHUNK = Chunk(chunk_id="chk_1", graph_id="gr_1", work_refs=[], minted_at=_T0)


class _FakeUnit:
    def lock_chunks(self, chunk_ids: Sequence[str]) -> LockedTransaction:
        return cast(LockedTransaction, object())


class _FakeTransactions:
    @contextmanager
    def begin(self) -> Generator[Transaction]:
        yield cast(Transaction, _FakeUnit())


class _FakeFacts:
    """A chunk with no status facts counts as held, so ``load_facts`` answers ``None``."""

    def load_facts(self, chunk_id: str, *, transaction: Transaction | None = None) -> None:
        return None

    def __getattr__(self, name: str) -> Any:
        raise NotImplementedError(f"DetachService should not touch facts.{name!r}")


@dataclass
class _FakeChunkRepo:
    """Only ``route_of`` and ``record_route_released`` are live; anything else is a bug.

    Callers wrap an instance in :func:`_as_route` for pyright's structural check."""

    route: Route | None = None
    released: list[tuple[str, datetime]] = field(default_factory=list[tuple[str, datetime]])
    causes: list[RouteReleaseCause | None] = field(default_factory=list[RouteReleaseCause | None])
    expected: list[RunnerLifecycleVersion | None] = field(default_factory=list[RunnerLifecycleVersion | None])

    def route_of(self, chunk_id: str, *, transaction: Transaction | None = None) -> Route | None:
        return self.route

    def record_route_released(
        self,
        chunk_id: str,
        *,
        at: datetime,
        cause: RouteReleaseCause,
        reason: str | None = None,
        expected_runner: RunnerLifecycleVersion | None = None,
        transaction: LockedTransaction,
    ) -> None:
        self.released.append((chunk_id, at))
        self.causes.append(cause)
        self.expected.append(expected_runner)

    def __getattr__(self, name: str) -> Any:
        raise NotImplementedError(f"DetachService should not touch {name!r}")


def _as_route(repo: _FakeChunkRepo) -> IWriteChunkRouteRepository:
    """Assert the fake satisfies the Protocol DetachService depends on (see module docstring)."""
    return cast(IWriteChunkRouteRepository, repo)


def _route(chunk_id: str = "chk_1") -> Route:
    return Route(chunk_id=chunk_id, runner_id="rn_1", workspace_id="ws_1", environment_ids=["env_1"], created_at=_T0)


def _service(route: Route | None, *, clock: FixedClock | None = None) -> tuple[DetachService, _FakeChunkRepo]:
    repo = _FakeChunkRepo(route)
    service = DetachService(
        route=_as_route(repo),
        facts=cast(IReadChunkFactsRepository, _FakeFacts()),
        transactions=cast(IHubTransactions, _FakeTransactions()),
        clock=clock or FixedClock(instant=_T0),
        acts=RecordedActs(),
    )
    return service, repo


def test_detach_releases_the_live_route_with_the_injected_clocks_now() -> None:
    service, repo = _service(_route())

    service.detach(_CHUNK, by=person())

    assert repo.released == [("chk_1", _T0)]


def test_detach_raises_not_routed_and_writes_nothing_when_there_is_no_live_route() -> None:
    service, repo = _service(None)

    with pytest.raises(NotRouted):
        service.detach(_CHUNK, by=person())

    assert repo.released == []


def test_detach_uses_the_injected_clock_not_the_wall_clock() -> None:
    later = datetime(2026, 6, 1, tzinfo=UTC)
    service, repo = _service(_route(), clock=FixedClock(instant=later))

    service.detach(_CHUNK, by=person())

    assert repo.released == [("chk_1", later)]


def test_detach_records_its_own_cause() -> None:
    service, repo = _service(_route())

    service.detach(_CHUNK, by=person())

    assert repo.causes == [RouteReleaseCause.DETACH]


def test_retirements_release_records_its_own_cause() -> None:
    service, repo = _service(_route())

    service.release_held(_CHUNK, runner=RunnerLifecycleVersion("rn_1", 4))

    assert repo.causes == [RouteReleaseCause.RETIREMENT]
    assert repo.expected == [RunnerLifecycleVersion("rn_1", 4)]
