"""CompleteService (unit tier) — the operator's manual chunk completion.

A fake stands in for the lifecycle store and the locked-transaction seam — only
``record_completion`` and the locked ``load_facts`` read are meaningfully implemented;
every other seam raises loudly if called, mirroring ``StopService``'s own split. The
service stamps ``at`` from its injected clock once the row lock is held, never before it
(``bzh:store-exclusive-write``); the fake lock advances the clock while it waits so the
stamp pins that ordering. The already-``done`` guard is
re-derived from the locked transaction's own ``load_facts`` read, never a pre-lock snapshot."""

from __future__ import annotations

from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest

from tests.support.acts import RecordedActs, person
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.node_steps import Executor
from winter_fleet.hub.domain.chunk.errors import ChunkNotFound
from winter_fleet.hub.domain.chunk.event_log import EventLogService
from winter_fleet.hub.domain.chunk.flow_writes import LeverWrite, OpenSubmission
from winter_fleet.hub.domain.chunk.model import (
    Chunk,
    ChunkFacts,
    CloseEnqueueDecision,
    RouteCreatedFact,
    TransitionFact,
)
from winter_fleet.hub.domain.chunk.ports.events import IEventLogPublisher, IWriteChunkEventsRepository
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.lifecycle import IWriteChunkLifecycleRepository
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.graph.model import RESERVED_TERMINAL
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions, LockedTransaction, Transaction
from winter_fleet.hub.domain.operations.complete import CompleteService
from winter_fleet.hub.domain.projects.model import ProjectId

_T0 = datetime(2026, 1, 1, tzinfo=UTC)
_LOCK_WAIT = timedelta(seconds=5)
_CHUNK = Chunk(chunk_id="chk_1", graph_id="gr_1", work_refs=[], minted_at=_T0, project_id=ProjectId("prj_1"))


@dataclass
class _FakeChunkRepo:
    """Only ``record_completion`` is live — see module docstring."""

    completed: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
    stamps: list[datetime] = field(default_factory=list[datetime])
    decisions: list[CloseEnqueueDecision] = field(default_factory=list[CloseEnqueueDecision])
    close_skipped: tuple[int, ...] = ()
    _next_id: int = 1

    waiting: list[tuple[str, ...]] = field(default_factory=list[tuple[str, ...]])

    def record_completion(
        self,
        chunk_id: str,
        *,
        by: str,
        at: datetime,
        close_decision: CloseEnqueueDecision,
        waiting: Sequence[str],
        transaction: LockedTransaction,
    ) -> LeverWrite:
        assert transaction is _UNIT, "the completion is written on the unit's locked transaction"
        self.completed.append((chunk_id, by))
        self.waiting.append(tuple(waiting))
        self.stamps.append(at)
        self.decisions.append(close_decision)
        fact_id = self._next_id
        self._next_id += 1
        return LeverWrite(fact_id, close_skipped=self.close_skipped)

    def __getattr__(self, name: str) -> Any:
        raise NotImplementedError(f"CompleteService should not touch {name!r}")


_UNIT = cast(LockedTransaction, object())


@dataclass
class _FakeFlowSubmissions:
    """The chunk's open submissions — one mid-turn between two waiting — read only in the handle's unit."""

    def open_flow_submissions(
        self, chunk_id: str, *, transaction: Transaction | None = None
    ) -> tuple[OpenSubmission, ...]:
        assert transaction is _UNIT, "the waiting set is read on the handle's transaction"
        return (
            OpenSubmission(submission_id="fs_1", turn_open=False),
            OpenSubmission(submission_id="fs_2", turn_open=True),
            OpenSubmission(submission_id="fs_3", turn_open=False),
        )


class _FakeUnit:
    def lock_chunks(self, chunk_ids: Sequence[str]) -> LockedTransaction:
        return _UNIT


@dataclass
class _FakeFacts:
    chunk_facts: ChunkFacts | None

    def load_facts(self, chunk_id: str, *, transaction: Transaction | None = None) -> ChunkFacts | None:
        assert transaction is _UNIT, "the already-done guard is re-derived on the locked transaction"
        return self.chunk_facts


@dataclass
class _FakeRecord:
    chunk_facts: ChunkFacts | None

    def get(self, chunk_id: str, *, transaction: Transaction | None = None) -> Chunk | None:
        assert transaction is _UNIT, "the record is re-read on the locked transaction"
        return _CHUNK if self.chunk_facts is not None else None


@dataclass
class _FakeTransactions:
    clock: FixedClock
    held: bool = False

    @contextmanager
    def begin(self) -> Generator[Transaction]:
        self.clock.advance(_LOCK_WAIT)  # time passes while the lock is awaited
        self.held = True
        try:
            yield cast(Transaction, _FakeUnit())
        finally:
            self.held = False


@dataclass
class _FakePublisher:
    """Records each ``event-logged`` frame, and whether the completion's lock was still held when it published."""

    transactions: _FakeTransactions
    published: list[tuple[str, str | None, str | None, bool]] = field(
        default_factory=list[tuple[str, str | None, str | None, bool]]
    )

    def publish_event_logged(
        self,
        *,
        severity: str,
        kind: str,
        chunk_id: str | None,
        runner_id: str | None,
        runner_name: str | None = None,
        key: str | None = None,
        project_id: str | None = None,
    ) -> int:
        self.published.append((kind, key, project_id, self.transactions.held))
        return len(self.published)


def _service(
    facts: ChunkFacts | None, *, close_skipped: tuple[int, ...] = ()
) -> tuple[CompleteService, _FakeChunkRepo, _FakePublisher]:
    repo = _FakeChunkRepo(close_skipped=close_skipped)
    clock = FixedClock(_T0)
    fake_transactions = _FakeTransactions(clock)
    publisher = _FakePublisher(fake_transactions)
    service = CompleteService(
        lifecycle=cast(IWriteChunkLifecycleRepository, repo),
        submissions=_FakeFlowSubmissions(),
        facts=cast(IReadChunkFactsRepository, _FakeFacts(facts)),
        record=cast(IReadChunkRecordRepository, _FakeRecord(facts)),
        transactions=cast(IHubTransactions, fake_transactions),
        clock=clock,
        closer_available=lambda source: source == "hub",
        events=EventLogService(
            events=cast(IWriteChunkEventsRepository, None), publisher=cast(IEventLogPublisher, publisher)
        ),
        acts=RecordedActs(),
    )
    return service, repo, publisher


def _not_ready_facts() -> ChunkFacts:
    return ChunkFacts(minted=True)


def _running_facts() -> ChunkFacts:
    return ChunkFacts(minted=True, routes_created=[RouteCreatedFact(created_at=_T0)])


def _stopped_facts() -> ChunkFacts:
    return ChunkFacts(minted=True, stopped=True, stopped_at=_T0)


def _done_via_transition_facts() -> ChunkFacts:
    return ChunkFacts(
        minted=True,
        delivery_landed=True,
        transitions=[
            TransitionFact(to_node_id=RESERVED_TERMINAL, to_node_executor=Executor.HUB, epoch=1, recorded_at=_T0),
        ],
    )


def _done_via_operator_completion_facts() -> ChunkFacts:
    return ChunkFacts(minted=True, operator_completed=True, operator_completed_at=_T0)


@pytest.mark.parametrize(
    "facts_factory",
    [_not_ready_facts, _running_facts, _stopped_facts],
    ids=["not_ready", "running", "stopped"],
)
def test_complete_allows_every_non_done_status(facts_factory: Callable[[], ChunkFacts]) -> None:
    service, repo, _ = _service(facts_factory())

    written = service.complete(_CHUNK, by=person("operator"))

    assert written == LeverWrite(1)
    assert repo.completed == [("chk_1", "operator")]
    assert repo.decisions == [CloseEnqueueDecision(closable=frozenset(), skipped=frozenset())]


@pytest.mark.parametrize(
    "facts_factory",
    [_done_via_transition_facts, _done_via_operator_completion_facts],
    ids=["done_via_transition", "done_via_operator_completion"],
)
def test_complete_is_a_no_op_on_an_already_done_chunk(facts_factory: Callable[[], ChunkFacts]) -> None:
    """Idempotent by no-op — no second fact, never refused."""
    service, repo, _ = _service(facts_factory())

    fact_id = service.complete(_CHUNK, by=person("operator"))

    assert fact_id is None
    assert repo.completed == []


def test_complete_records_who_completed_it() -> None:
    service, repo, _ = _service(_not_ready_facts())

    service.complete(_CHUNK, by=person("paul"))

    assert repo.completed == [("chk_1", "paul")]


def test_complete_raises_chunk_not_found_for_a_chunk_gone_under_the_lock() -> None:
    """A `None` load off the locked handle means gone under this lock — refuse rather
    than substitute a synthetic status, mirroring `DeleteService.delete`."""
    service, repo, _ = _service(None)

    with pytest.raises(ChunkNotFound):
        service.complete(_CHUNK, by=person("operator"))

    assert repo.completed == []


def test_complete_stamps_at_after_the_row_lock_is_taken() -> None:
    service, repo, _ = _service(_not_ready_facts())

    service.complete(_CHUNK, by=person("operator"))

    assert repo.stamps == [_T0 + _LOCK_WAIT]


def test_complete_publishes_the_close_skip_events_it_wrote_once_the_lock_is_released() -> None:
    service, _, publisher = _service(_not_ready_facts(), close_skipped=(7, 8))

    service.complete(_CHUNK, by=person("operator"))

    assert publisher.published == [
        ("work-item-close-skipped", "event_log:7", "prj_1", False),
        ("work-item-close-skipped", "event_log:8", "prj_1", False),
    ]


def test_complete_publishes_nothing_when_it_wrote_no_close_skip() -> None:
    service, _, publisher = _service(_not_ready_facts())

    service.complete(_CHUNK, by=person("operator"))

    assert publisher.published == []


def test_complete_names_the_waiting_submissions_it_read_on_the_handle_unit() -> None:
    """The completion withdraws the submissions waiting their turn, in arrival order; one mid-turn is left to its
    turn."""
    service, repo, _ = _service(_running_facts())

    service.complete(_CHUNK, by=person("operator"))

    assert repo.waiting == [("fs_1", "fs_3")]
