"""ApplyService and DecisionService under the row lock (unit tier).

The fake transaction selects post-race facts, while the pre-lock
``load_facts`` answers the pre-race ones — so each case observes only what the service re-derives
under the lock: a racer's landed movement answered as its replay, or a racer that moved the
chunk, escalated, or asked at the same epoch refused before any write. The record writers are spies; every other port raises on an unexpected call."""

from __future__ import annotations

from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import Any, cast

import pytest

from tests.support.acts import RecordedActs
from tests.support.completion_facts import (
    AT_BUILD,
    BUILD,
    CHUNK,
    DELIVERY,
    GRAPH,
    T1,
    completion_submission,
    decision_fact,
    gate_decision,
    migration_fact,
)
from winter_fleet.foundation.artifacts import ArtifactKind
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.migration_source import MigrationSource
from winter_fleet.foundation.node_steps import ApplyOutcome, Executor
from winter_fleet.hub.domain.chunk.event_log import EventLogService
from winter_fleet.hub.domain.chunk.model import (
    Chunk,
    ChunkFacts,
    EscalationFact,
    GateDecision,
    IntendedMigration,
    QuestionFact,
    RestartFact,
    TransitionFact,
    decide_close_enqueue,
)
from winter_fleet.hub.domain.chunk.ports.artifacts import IReadChunkArtifactsRepository
from winter_fleet.hub.domain.chunk.ports.decisions import DecisionWrite, IWriteChunkDecisionsRepository
from winter_fleet.hub.domain.chunk.ports.escalations import IWriteChunkEscalationsRepository
from winter_fleet.hub.domain.chunk.ports.events import IEventLogPublisher, IWriteChunkEventsRepository
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.fence import Claimant, EpochAdmission, FenceRefusal
from winter_fleet.hub.domain.chunk.ports.movement import IWriteChunkMovementRepository, MigrationWrite, TransitionWrite
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.chunk.ports.route import IReadChunkRouteRepository, IWriteChunkRouteRepository
from winter_fleet.hub.domain.execution.apply import ApplyResult, ApplyService
from winter_fleet.hub.domain.execution.auth.shell import ShellAdmission
from winter_fleet.hub.domain.execution.completion import MigrationTargets
from winter_fleet.hub.domain.execution.decisions import DecisionService
from winter_fleet.hub.domain.execution.envelope import Arrival
from winter_fleet.hub.domain.execution.submissions import CompletionArtifact, GateSubmission
from winter_fleet.hub.domain.graph.model import RESERVED_TERMINAL
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions, LockedTransaction
from winter_fleet.hub.domain.runners.registration import IReadRunnerRegistry, RetiredRunnerGuard
from winter_fleet.hub.domain.runners.route import Route

_LOCK_WAIT = timedelta(seconds=5)
_HAND_OFF = MigrationTargets(cross_graph=DELIVERY, intended=None, follow_latest=None)
_D_BUILD = "nd_d_build"
_D_LAND = "nd_d_land"


def _raise(port: str, name: str) -> Any:
    raise NotImplementedError(f"the service should not touch {port}.{name!r}")


@dataclass
class _Ports:
    """Every port the services hold. Only the probes and the ``*_locked`` spies answer."""

    pre_lock: ChunkFacts
    under_lock: ChunkFacts | None = None
    migrations: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    transitions: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    decisions: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    wakes: int = 0
    migration_transactions: list[object] = field(default_factory=list[object])
    transition_transactions: list[object] = field(default_factory=list[object])
    fact_transactions: list[object] = field(default_factory=list[object])
    unlocked_fact_loads: int = 0
    route_transactions: list[object | None] = field(default_factory=list[object | None])
    refusal: FenceRefusal | None = None
    gate: GateDecision | None = None
    route: Route | None = None

    # facts
    def load_facts(self, chunk_id: str, *, transaction: object = None) -> ChunkFacts | None:
        if transaction is None:
            self.unlocked_fact_loads += 1
        else:
            self.fact_transactions.append(transaction)
        return self.pre_lock if transaction is None else self.under_lock

    # movement
    def accepted_migration(self, chunk_id: str, *, from_node_id: str, epoch: int) -> bool:
        return False

    def accepted_transition_target(self, chunk_id: str, *, from_node_id: str, epoch: int) -> str | None:
        return None

    def record_migration(
        self, chunk_id: str, *, transaction: LockedTransaction, **kwargs: Any
    ) -> MigrationWrite | FenceRefusal:
        self.migration_transactions.append(transaction)
        self.migrations.append({"chunk_id": chunk_id, **kwargs})
        return self.refusal or MigrationWrite("mg_recorded")

    def record_transition(self, *, transaction: LockedTransaction, **kwargs: Any) -> TransitionWrite | FenceRefusal:
        self.transition_transactions.append(transaction)
        self.transitions.append(kwargs)
        return self.refusal or TransitionWrite()

    # decisions
    def get_decision(self, decision_id: str, *, transaction: object = None) -> GateDecision | None:
        return self.gate

    def find_decision(self, chunk_id: str, *, node_id: str, epoch: int) -> None:
        return None

    def record_decision(self, **kwargs: Any) -> DecisionWrite | FenceRefusal:
        kwargs.pop("transaction", None)
        self.decisions.append(kwargs)
        return self.refusal or DecisionWrite(wrote=True)

    # route / artifacts / registry / hub executor
    def route_of(self, chunk_id: str, *, transaction: object = None) -> Route | None:
        self.route_transactions.append(transaction)
        return self.route

    def load_latest_artifacts(self, chunk_id: str, *, through_epoch: int | None = None) -> list[Any]:
        return []

    def is_retired(self, runner_id: str) -> bool:
        return False

    def wake(self) -> None:
        self.wakes += 1

    @property
    def writes(self) -> list[dict[str, Any]]:
        return [*self.migrations, *self.transitions, *self.decisions]

    def __getattr__(self, name: str) -> Any:
        return _raise("port", name)


@dataclass
class FakeTransactions:
    """One unit whose lock wait passes time; the facts a port reads in it are the ones under the lock."""

    clock: FixedClock
    locked_ids: list[list[str]] = field(default_factory=list[list[str]])

    @contextmanager
    def begin(self) -> Generator[Any]:
        self.clock.advance(_LOCK_WAIT)  # time passes while the lock is awaited
        yield self

    def lock_chunks(self, chunk_ids: Sequence[str]) -> object:
        self.locked_ids.append(list(chunk_ids))
        return self


def _events(ports: _Ports) -> EventLogService:
    """The event log over the untouchable ports: a write that skipped no close publishes nothing."""
    return EventLogService(events=cast(IWriteChunkEventsRepository, ports), publisher=cast(IEventLogPublisher, ports))


def _wired(under_lock: ChunkFacts | None, *, pre_lock: ChunkFacts = AT_BUILD) -> tuple[_Ports, FixedClock, Any]:
    assert under_lock != pre_lock, "a race case needs the lock to see facts the pre-lock read did not"
    ports = _Ports(pre_lock=pre_lock, under_lock=under_lock)
    clock = FixedClock(T1 + timedelta(hours=1))
    return ports, clock, FakeTransactions(clock)


def _apply_service(under_lock: ChunkFacts | None) -> tuple[ApplyService, _Ports, FixedClock]:
    service, ports, clock, _exclusive = _apply_service_with_lock(under_lock)
    return service, ports, clock


def _apply_service_with_lock(
    under_lock: ChunkFacts | None,
) -> tuple[ApplyService, _Ports, FixedClock, FakeTransactions]:
    ports, clock, exclusive = _wired(under_lock)
    service = ApplyService(
        shell=ShellAdmission(
            routes=cast(IReadChunkRouteRepository, ports),
            registry=cast(IReadRunnerRegistry, ports),
            facts=cast(IReadChunkFactsRepository, ports),
        ),
        facts=cast(IReadChunkFactsRepository, ports),
        records=cast(IReadChunkRecordRepository, ports),
        movement=cast(IWriteChunkMovementRepository, ports),
        decisions=cast(IWriteChunkDecisionsRepository, ports),
        escalations=cast(IWriteChunkEscalationsRepository, ports),
        transactions=cast(IHubTransactions, exclusive),
        route=cast(IReadChunkRouteRepository, ports),
        artifacts=cast(IReadChunkArtifactsRepository, ports),
        retired=RetiredRunnerGuard(registry=cast(Any, ports)),
        clock=clock,
        hub_step_wake=ports,
        label=lambda _ref: None,
        closer_available=lambda source: source == "hub",
        events=_events(ports),
    )
    return service, ports, clock, exclusive


def _decision_service(under_lock: ChunkFacts) -> tuple[DecisionService, _Ports, FixedClock]:
    ports, clock, _exclusive = _wired(under_lock)
    service = DecisionService(
        facts=cast(IReadChunkFactsRepository, ports),
        route=cast(IWriteChunkRouteRepository, ports),
        decisions=cast(IWriteChunkDecisionsRepository, ports),
        transactions=cast(IHubTransactions, FakeTransactions(clock)),
        retired=RetiredRunnerGuard(registry=cast(Any, ports)),
        clock=clock,
        closer_available=lambda source: source == "hub",
        events=_events(ports),
        acts=RecordedActs(),
    )
    return service, ports, clock


def _hand_off(under_lock: ChunkFacts | None) -> tuple[ApplyResult, _Ports, FixedClock]:
    service, ports, clock = _apply_service(under_lock)
    return (
        service.apply(
            CHUNK, GRAPH, ports.pre_lock, completion_submission("hand-off", lease_id="lease_1"), targets=_HAND_OFF
        ),
        ports,
        clock,
    )


def _ship(under_lock: ChunkFacts, *, chunk: Chunk = CHUNK, targets: MigrationTargets | None = None) -> Any:
    service, ports, clock = _apply_service(under_lock)
    return (
        service.apply(chunk, GRAPH, ports.pre_lock, completion_submission("ship", lease_id="lease_1"), targets=targets),
        ports,
        clock,
    )


# --- the racer's state the lock reveals ---------------------------------------------------------

_LATER = T1 + timedelta(minutes=5)
_MOVED = replace(
    AT_BUILD,
    transitions=[TransitionFact(to_node_id="nd_review", to_node_executor=Executor.RUNNER, epoch=1, recorded_at=_LATER)],
)
_ESCALATED = replace(AT_BUILD, escalations=[EscalationFact(epoch=1, recorded_at=_LATER)])
_ASKED = replace(AT_BUILD, questions=[QuestionFact(question_id="qn_racer", asked_at=_LATER, epoch=1)])
_INCOHERENT = pytest.mark.parametrize(
    ("under_lock", "detail"),
    [
        (_MOVED, "not the chunk's current node `review` at epoch 1"),
        (_ESCALATED, "the attempt at epoch 1 escalated"),
        (_ASKED, "question qn_racer is open"),
    ],
    ids=["moved", "escalated", "asked"],
)


def _transitioned_from_build(to_node_id: str) -> ChunkFacts:
    raced = TransitionFact(
        to_node_id=to_node_id, to_node_executor=Executor.RUNNER, epoch=1, recorded_at=_LATER, from_node_id="nd_build"
    )
    return replace(AT_BUILD, transitions=[raced])


def _migrated_from_build(executor: Executor = Executor.RUNNER) -> ChunkFacts:
    return replace(AT_BUILD, migrations=[migration_fact(MigrationSource.AUTHORED_EDGE, executor)])


# --- _land_migration: a fresh migration ---------------------------------------------------------


@pytest.mark.parametrize(
    ("under_lock", "terminal"),
    [
        (replace(AT_BUILD, promoted=False), False),
        (replace(AT_BUILD, stopped=True, stopped_at=_LATER), True),
        (replace(AT_BUILD, operator_completed=True, operator_completed_at=_LATER), True),
    ],
    ids=["live", "stopped", "done"],
)
def test_a_migration_is_handed_the_terminal_verdict_its_locked_facts_derive(
    under_lock: ChunkFacts, terminal: bool
) -> None:
    _result, ports, _clock = _hand_off(under_lock)

    assert [m["terminal"] for m in ports.migrations] == [terminal]


def test_a_fresh_cross_graph_migration_records_once_with_the_landing_and_the_claimant() -> None:
    # The lock sees an unrelated later lease — no movement at (nd_build, 1).
    result, ports, clock = _hand_off(replace(AT_BUILD, promoted=False))

    assert ports.migrations == [
        {
            "chunk_id": "chk_1",
            "from_node_id": "nd_build",
            "from_graph_id": "gr_a",
            "to_graph_id": "gr_d",
            "landed_node_id": _D_BUILD,
            "choice_name": "hand-off",
            "decision_id": None,
            "model": "opus",
            "source": MigrationSource.AUTHORED_EDGE,
            "epoch": 1,
            "admission": EpochAdmission.CURRENT,
            "terminal": False,
            "claimant": Claimant("runner-a", "lease_1"),
            "at": clock.now(),
            "artifacts": [],
            "close_decision": decide_close_enqueue([], lambda _: True),
            "release_route": True,
            "clear_intent": False,
            "migration_id": ports.migrations[0]["migration_id"],
        }
    ]
    assert ports.migrations[0]["migration_id"].startswith("mg_")
    assert (result.outcome, result.migration_id) == (ApplyOutcome.MIGRATED, "mg_recorded")
    assert result.fresh_migration
    assert ports.wakes == 0


def test_a_migration_landing_on_a_hub_node_keeps_the_route_and_hands_the_node_to_the_hub() -> None:
    chunk = replace(CHUNK, intended_migration=IntendedMigration.toward("gr_d", "land"))
    targets = MigrationTargets(cross_graph=None, intended=DELIVERY, follow_latest=None)

    result, ports, _clock = _ship(replace(AT_BUILD, promoted=False), chunk=chunk, targets=targets)

    assert [(m["landed_node_id"], m["release_route"], m["clear_intent"]) for m in ports.migrations] == [
        (_D_LAND, False, True)
    ]
    assert ports.wakes == 1
    assert (result.outcome, result.migration_id) == (ApplyOutcome.HUB_NODE_TAKEN, "mg_recorded")
    assert not result.fresh_migration  # only a MIGRATED answer is a fresh migration


def test_a_fenced_migration_write_answers_the_refusal() -> None:
    service, ports, _clock = _apply_service(replace(AT_BUILD, promoted=False))
    ports.refusal = FenceRefusal.stale(1, latest=2)

    result = service.apply(CHUNK, GRAPH, ports.pre_lock, completion_submission("hand-off"), targets=_HAND_OFF)

    assert (result.outcome, result.detail) == (ApplyOutcome.FAILURE, "stale epoch 1; chunk is at 2")
    assert len(ports.migrations) == 1


def test_a_migration_locks_reads_and_writes_the_submitted_chunk_through_the_lock_handle() -> None:
    service, ports, _clock, exclusive = _apply_service_with_lock(replace(AT_BUILD, promoted=False))

    service.apply(CHUNK, GRAPH, ports.pre_lock, completion_submission("hand-off"), targets=_HAND_OFF)

    assert exclusive.locked_ids == [["chk_1"]]
    assert ports.migration_transactions == [exclusive]
    assert ports.fact_transactions == [exclusive]


def test_a_migration_lands_its_artifacts_at_the_node_and_epoch_it_left() -> None:
    service, ports, _clock = _apply_service(replace(AT_BUILD, promoted=False))
    note = CompletionArtifact(name="notes", kind=ArtifactKind.ASSET, content="done")

    service.apply(CHUNK, GRAPH, ports.pre_lock, completion_submission("hand-off", artifacts=(note,)), targets=_HAND_OFF)

    [migration] = ports.migrations
    assert [(a.name, a.data, a.chunk_id, a.node_id, a.node_name, a.epoch) for a in migration["artifacts"]] == [
        ("notes", "done", "chk_1", "nd_build", "build", 1)
    ]


def test_a_gate_resolving_migration_records_the_decision_it_resolves() -> None:
    held = [decision_fact(node_id="nd_build", resolved=True)]
    service, ports, _clock = _apply_service(replace(AT_BUILD, promoted=False, decisions=held))
    ports.pre_lock = replace(AT_BUILD, decisions=held)
    ports.gate = gate_decision(node_id="nd_build", resolved="hand-off")

    service.apply(
        CHUNK, GRAPH, ports.pre_lock, completion_submission("hand-off", decision_id="dec_1"), targets=_HAND_OFF
    )

    assert [m["decision_id"] for m in ports.migrations] == ["dec_1"]


def test_a_restarted_gate_reads_the_holding_route_in_the_migration_write_transaction() -> None:
    held = [decision_fact(node_id="nd_build", resolved=True)]
    restarted = RestartFact("nd_build", "nd_build", "gr_a", 1, T1)
    facts = replace(AT_BUILD, decisions=held, restarts=[restarted])
    service, ports, _clock, transaction = _apply_service_with_lock(replace(facts, promoted=False))
    ports.pre_lock = facts
    ports.gate = gate_decision(node_id="nd_build", resolved="hand-off")
    ports.route = Route("chk_1", "runner-a", "ws_1", [], T1)

    result = service.apply(
        CHUNK, GRAPH, ports.pre_lock, completion_submission("hand-off", decision_id="dec_1"), targets=_HAND_OFF
    )

    assert result.outcome is ApplyOutcome.MIGRATED
    assert ports.migrations[0]["claimant"] is None
    assert ports.migration_transactions == [transaction]
    assert ports.route_transactions == [None, transaction]


def test_a_migration_of_a_chunk_the_lock_cannot_find_answers_the_unknown_chunk() -> None:
    result, ports, _clock = _hand_off(None)

    assert ports.writes == []
    assert (result.outcome, result.detail) == (ApplyOutcome.FAILURE, "unknown chunk chk_1")


# --- races at the same (node, epoch): answered as the replay, never written twice ---------------


def test_a_migration_racing_a_landed_transition_answers_the_transitions_replay() -> None:
    result, ports, _clock = _hand_off(_transitioned_from_build(RESERVED_TERMINAL))

    assert ports.writes == []
    assert (result.outcome, result.transition_id, result.migration_id) == (ApplyOutcome.DONE, None, None)


def test_a_migration_racing_a_transition_onto_a_runner_node_answers_its_envelope() -> None:
    result, ports, _clock = _hand_off(_transitioned_from_build("nd_review"))

    assert ports.writes == []
    assert result.outcome is ApplyOutcome.NEXT
    envelope = result.envelope
    assert envelope is not None
    assert (envelope.chunk, envelope.graph, envelope.node.node_id) == (CHUNK, GRAPH, "nd_review")
    assert envelope.arrival_addendum == Arrival.of_choice(GRAPH, BUILD, "hand-off").addendum


@pytest.mark.parametrize(
    ("executor", "outcome"),
    [(Executor.RUNNER, ApplyOutcome.MIGRATED), (Executor.HUB, ApplyOutcome.HUB_NODE_TAKEN)],
    ids=["runner_landing", "hub_landing"],
)
def test_a_duplicate_migration_answers_as_a_replay_with_no_second_write(
    executor: Executor, outcome: ApplyOutcome
) -> None:
    result, ports, _clock = _hand_off(_migrated_from_build(executor))

    assert ports.writes == []
    assert ports.wakes == 0
    assert (result.outcome, result.migration_id) == (outcome, None)
    assert not result.fresh_migration


def test_a_plain_completion_racing_a_landed_migration_answers_the_migrations_replay() -> None:
    result, ports, _clock = _ship(_migrated_from_build())

    assert ports.writes == []
    assert (result.outcome, result.detail, result.transition_id) == (
        ApplyOutcome.MIGRATED,
        "chunk already migrated (replay)",
        None,
    )


# --- in-lock attempt coherence: a racer at the same epoch refuses the write ---------------------


@_INCOHERENT
def test_a_migration_is_refused_under_the_lock_when_a_racer_left_the_attempt_incoherent(
    under_lock: ChunkFacts, detail: str
) -> None:
    result, ports, _clock = _hand_off(under_lock)

    assert ports.writes == []
    assert result.outcome is ApplyOutcome.FAILURE
    assert result.detail is not None and detail in result.detail


@_INCOHERENT
def test_a_plain_transition_is_refused_under_the_lock_when_a_racer_left_the_attempt_incoherent(
    under_lock: ChunkFacts, detail: str
) -> None:
    result, ports, _clock = _ship(under_lock)

    assert ports.writes == []
    assert result.outcome is ApplyOutcome.FAILURE
    assert detail in result.detail


@_INCOHERENT
def test_a_gate_decision_is_refused_under_the_lock_when_a_racer_left_the_attempt_incoherent(
    under_lock: ChunkFacts, detail: str
) -> None:
    service, ports, _clock = _decision_service(under_lock)

    result = service.submit(CHUNK, GRAPH, GateSubmission(from_node_id="nd_build", epoch=1, runner_id="runner-a"))

    assert ports.writes == []
    assert result.outcome is ApplyOutcome.FAILURE
    assert detail in result.detail


def test_a_coherent_gate_decision_records_once_under_the_lock() -> None:
    service, ports, clock = _decision_service(replace(AT_BUILD, promoted=False))

    result = service.submit(
        CHUNK, GRAPH, GateSubmission(from_node_id="nd_build", epoch=1, runner_id="runner-a", lease_id="lease_1")
    )

    assert [(d["node_id"], d["epoch"], d["claimant"], d["at"]) for d in ports.decisions] == [
        (BUILD.node_id, 1, Claimant("runner-a", "lease_1"), clock.now())
    ]
    assert result.outcome is ApplyOutcome.PARKED_AT_GATE
    assert result.decision_id == ports.decisions[0]["decision_id"]


def test_transition_reads_and_writes_in_the_locked_unit() -> None:
    service, ports, _clock, transactions = _apply_service_with_lock(replace(AT_BUILD, promoted=False))

    result = service.apply(CHUNK, GRAPH, ports.pre_lock, completion_submission("ship", lease_id="lease_1"))

    assert result.outcome is ApplyOutcome.DONE
    assert transactions.locked_ids == [[CHUNK.chunk_id]]
    assert ports.fact_transactions == [transactions]
    assert ports.transition_transactions == [transactions]


def test_apply_loads_no_facts_ahead_of_its_write_unit() -> None:
    service, ports, _clock, transactions = _apply_service_with_lock(replace(AT_BUILD, promoted=False))

    service.apply(CHUNK, GRAPH, AT_BUILD, completion_submission("ship", lease_id="lease_1"))

    assert (ports.unlocked_fact_loads, ports.fact_transactions) == (0, [transactions])


def test_apply_answers_the_unknown_chunk_for_a_caller_holding_no_facts() -> None:
    service, ports, _clock = _apply_service(replace(AT_BUILD, promoted=False))

    result = service.apply(CHUNK, GRAPH, None, completion_submission("ship", lease_id="lease_1"))

    assert (result.outcome, result.detail) == (ApplyOutcome.FAILURE, "unknown chunk chk_1")
    assert (ports.writes, ports.unlocked_fact_loads) == ([], 0)
