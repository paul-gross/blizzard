"""PauseService (unit tier) — the operator's per-chunk brake, facts only.

A fake stands in for the lifecycle store — only ``record_pause`` and the locked ``load_facts`` read are meaningfully
implemented; every other seam raises loudly if called. ``facts`` is the caller's own
already-loaded value now (``bzh:domain-takes-objects``), so each test builds it directly
rather than handing it to the service through a fake repo."""

from __future__ import annotations

from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, cast

import pytest

from tests.support.acts import RecordedActs, person
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.node_steps import Executor
from winter_fleet.hub.domain.accountability.model import RunnerActor, ViaKind
from winter_fleet.hub.domain.chunk.errors import ChunkNotFound
from winter_fleet.hub.domain.chunk.model import (
    Chunk,
    ChunkFacts,
    EscalationFact,
    PauseFact,
    QuestionFact,
    RouteCreatedFact,
    TransitionFact,
)
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.lifecycle import IWriteChunkLifecycleRepository
from winter_fleet.hub.domain.graph.model import RESERVED_TERMINAL
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions, LockedTransaction, Transaction
from winter_fleet.hub.domain.operations.pause import ChunkNotPausable, PauseService

_T0 = datetime(2026, 1, 1, tzinfo=UTC)
_CHUNK = Chunk(chunk_id="chk_1", graph_id="gr_1", work_refs=[], minted_at=_T0)


@dataclass
class _FakeChunkRepo:
    """Only the two pause writes and the locked ``facts`` read are live; anything else is a bug.
    ``facts_under_lock`` is what the row-locked read answers."""

    recorded: list[tuple[str, bool, str, datetime]] = field(default_factory=list[tuple[str, bool, str, datetime]])
    facts_under_lock: ChunkFacts | None = None

    def record_pause(
        self, chunk_id: str, *, paused: bool, by: str, at: datetime, transaction: Transaction | None = None
    ) -> None:
        self.recorded.append((chunk_id, paused, by, at))

    @contextmanager
    def begin(self) -> Generator[Transaction]:
        yield cast(Transaction, _FakeUnit())

    def load_facts(self, chunk_id: str, *, transaction: Transaction | None = None) -> ChunkFacts | None:
        return self.facts_under_lock

    def __getattr__(self, name: str) -> Any:
        raise NotImplementedError(f"PauseService should not touch {name!r}")


class _FakeUnit:
    def lock_chunks(self, chunk_ids: Sequence[str]) -> LockedTransaction:
        return cast(LockedTransaction, self)


def _as_lifecycle(repo: _FakeChunkRepo) -> IWriteChunkLifecycleRepository:
    return cast(IWriteChunkLifecycleRepository, repo)


def _as_facts(repo: _FakeChunkRepo) -> IReadChunkFactsRepository:
    return cast(IReadChunkFactsRepository, repo)


def _as_transactions(repo: _FakeChunkRepo) -> IHubTransactions:
    return cast(IHubTransactions, repo)


def _service(repo: _FakeChunkRepo, acts: RecordedActs | None = None) -> PauseService:
    return PauseService(
        lifecycle=_as_lifecycle(repo),
        facts=_as_facts(repo),
        acts=acts or RecordedActs(),
        transactions=_as_transactions(repo),
        clock=FixedClock(instant=_T0),
    )


def _paused(facts: ChunkFacts) -> ChunkFacts:
    return replace(facts, pauses=[PauseFact(paused=True, set_at=_T0, set_by="operator")])


def _running_facts() -> ChunkFacts:
    return ChunkFacts(minted=True, routes_created=[RouteCreatedFact(created_at=_T0)])


def _ready_facts() -> ChunkFacts:
    return ChunkFacts(minted=True, promoted=True)


def _waiting_on_human_facts() -> ChunkFacts:
    return ChunkFacts(
        minted=True,
        routes_created=[RouteCreatedFact(created_at=_T0)],
        questions=[QuestionFact(question_id="qn_1", asked_at=_T0, answered=False)],
    )


def _needs_human_facts() -> ChunkFacts:
    return ChunkFacts(
        minted=True,
        routes_created=[RouteCreatedFact(created_at=_T0)],
        escalations=[EscalationFact(epoch=1, recorded_at=_T0)],
    )


def _delivering_facts() -> ChunkFacts:
    return ChunkFacts(
        minted=True,
        routes_created=[RouteCreatedFact(created_at=_T0)],
        transitions=[TransitionFact(to_node_id="nd_deliver", to_node_executor=Executor.HUB, epoch=1, recorded_at=_T0)],
    )


def _stopped_facts() -> ChunkFacts:
    return ChunkFacts(minted=True, stopped=True)


def _done_facts() -> ChunkFacts:
    return ChunkFacts(
        minted=True,
        delivery_landed=True,
        transitions=[
            TransitionFact(to_node_id=RESERVED_TERMINAL, to_node_executor=Executor.HUB, epoch=1, recorded_at=_T0),
        ],
    )


@pytest.mark.parametrize(
    "facts_factory",
    [_done_facts, _stopped_facts, _delivering_facts],
    ids=["done", "stopped", "delivering"],
)
def test_pause_refuses_done_stopped_and_delivering(facts_factory: Callable[[], ChunkFacts]) -> None:
    repo = _FakeChunkRepo()
    service = _service(repo)

    with pytest.raises(ChunkNotPausable):
        repo.facts_under_lock = facts_factory()
        service.pause(_CHUNK, by=person("operator"))

    assert repo.recorded == []


@pytest.mark.parametrize(
    "facts_factory",
    [_running_facts, _ready_facts, _waiting_on_human_facts, _needs_human_facts],
    ids=["running", "ready", "waiting_on_human", "needs_human"],
)
def test_pause_allows_running_ready_and_human_gated_statuses(facts_factory: Callable[[], ChunkFacts]) -> None:
    # Decided: the lever stays broad — pause is not refused on waiting_on_human/needs_human.
    repo = _FakeChunkRepo()
    service = _service(repo)

    repo.facts_under_lock = facts_factory()
    service.pause(_CHUNK, by=person("operator"))

    assert repo.recorded == [("chk_1", True, "operator", _T0)]


@pytest.mark.parametrize(
    "facts_factory",
    [_done_facts, _stopped_facts, _delivering_facts],
    ids=["done", "stopped", "delivering"],
)
def test_resume_is_never_refused_not_even_for_the_statuses_pause_refuses(
    facts_factory: Callable[[], ChunkFacts],
) -> None:
    """Resume is unconditional — the refusal set governs `pause` only:
    pause must not engage on finished/in-flight work, but disengaging a brake is
    always safe."""
    repo = _FakeChunkRepo()
    service = _service(repo)

    repo.facts_under_lock = _paused(facts_factory())
    service.resume(_CHUNK, by=person("operator"))

    assert repo.recorded == [("chk_1", False, "operator", _T0)]


def test_a_pause_of_a_paused_chunk_writes_neither_a_fact_nor_an_act() -> None:
    repo, acts = _FakeChunkRepo(), RecordedActs()
    repo.facts_under_lock = _paused(_ready_facts())

    assert _service(repo, acts).pause(_CHUNK, by=person()) is None

    assert (repo.recorded, acts.acts) == ([], [])


def test_pause_refusal_carries_the_offending_status_on_the_exception() -> None:
    """The typed exception carries the status the 409 detail is built from."""
    repo = _FakeChunkRepo()
    service = _service(repo)

    with pytest.raises(ChunkNotPausable) as excinfo:
        repo.facts_under_lock = _delivering_facts()
        service.pause(_CHUNK, by=person("operator"))

    assert excinfo.value.status is ChunkStatus.DELIVERING
    assert excinfo.value.chunk_id == "chk_1"
    assert "delivering" in str(excinfo.value)
    assert "chk_1" in str(excinfo.value)


def test_a_resume_of_an_unpaused_chunk_writes_neither_a_fact_nor_an_act() -> None:
    repo, acts = _FakeChunkRepo(), RecordedActs()
    repo.facts_under_lock = _ready_facts()

    assert _service(repo, acts).resume(_CHUNK, by=person()) is None

    assert (repo.recorded, acts.acts) == ([], [])


@pytest.mark.parametrize("verb", ["pause", "resume"])
def test_either_verb_refuses_a_chunk_gone_under_the_lock(verb: str) -> None:
    repo = _FakeChunkRepo()

    with pytest.raises(ChunkNotFound):
        getattr(_service(repo), verb)(_CHUNK, by=person())


def test_a_runner_acts_for_itself_and_names_nobody() -> None:
    repo, acts = _FakeChunkRepo(), RecordedActs()
    repo.facts_under_lock = _ready_facts()

    _service(repo, acts).pause(_CHUNK, by=RunnerActor("rn_1", "larch"))

    assert repo.recorded == [("chk_1", True, "operator", _T0)]
    [act] = acts.acts
    assert (act.kind, act.user_id, act.via, act.via_id, act.via_name) == (
        "chunk.pause",
        None,
        ViaKind.RUNNER,
        "rn_1",
        "larch",
    )


def test_set_by_is_carried_onto_the_recorded_fact() -> None:
    repo = _FakeChunkRepo()
    service = _service(repo)

    repo.facts_under_lock = _ready_facts()
    service.pause(_CHUNK, by=person("paul"))

    assert repo.recorded == [("chk_1", True, "paul", _T0)]


def test_pause_uses_the_injected_clock_not_the_wall_clock() -> None:
    later = datetime(2026, 6, 1, tzinfo=UTC)
    clock = FixedClock(instant=later)
    repo = _FakeChunkRepo()
    service = PauseService(
        lifecycle=_as_lifecycle(repo),
        facts=_as_facts(repo),
        transactions=_as_transactions(repo),
        clock=clock,
        acts=RecordedActs(),
    )

    repo.facts_under_lock = _ready_facts()
    service.pause(_CHUNK, by=person("operator"))

    assert repo.recorded == [("chk_1", True, "operator", later)]


def test_pause_judges_the_status_read_under_the_row_lock_and_refuses_a_chunk_gone_there() -> None:
    repo = _FakeChunkRepo()
    service = _service(repo)

    repo.facts_under_lock = None
    with pytest.raises(ChunkNotFound):
        service.pause(_CHUNK, by=person("operator"))

    assert repo.recorded == []
