"""Claiming a chunk's route — ``ReadyQueue.claim_one`` off the ready queue, and
``InterruptedClaims.reconcile`` re-claiming a binding whose claim never landed (unit tier).

Each claim outcome is scripted at the hub seam; what a claim came to is read back through the
production outputs only — the return value, the next claim the queue makes, the held bindings,
the chunk-view invalidations, and the structured log."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, MutableMapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

import pytest
from structlog.testing import capture_logs

from tests.support.runner_fakes import (
    FIXTURE_RUNNER_ID,
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    SqlAlchemyRunnerStore,
    claimed_outcome,
    fixture_route,
    make_context,
    make_envelope,
    make_store,
    runner_store_errors,
    serving,
)
from tests.support.takeover_unit import record_local_pause_in_unit, record_requeue_in_unit, record_takeover_in_unit
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.claim_denials import ClaimDenialReason
from winter_fleet.foundation.fact_kinds import RUNNER_LOCALLY_PAUSED
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.hub.chunk_status_cache import ReadThroughChunkViews
from winter_fleet.runner.hub.client import (
    ClaimConflict,
    ClaimRequest,
    DependencyDenial,
    HubClientError,
    IncompatibleDenial,
    PausedDenial,
    QueueEntry,
    RouteClaimOutcome,
    TerminalDenial,
)
from winter_fleet.runner.lifecycle.claim import InterruptedClaims, ReadyQueue
from winter_fleet.runner.loop.context import LoopConfig
from winter_fleet.runner.node_steps.chunk_state import ChunkGate, ChunkPause, ChunkState

_NOW = datetime(2026, 7, 13, 12, 0, 0, tzinfo=UTC)
_CHOICES = [("pass", "meets criteria"), ("fail", "does not")]
_SPAWN_SUPPRESSED = "spawn suppressed — locally paused"
_HANDLE = WorkerHandle(session_id="sess-a", pid=100, process_start_time="start-100", pgid=100)


class _ScriptedClaimHub(FakeHub):
    """Each ``claim_route`` pops the next scripted outcome."""

    def __init__(self, outcomes: Iterable[RouteClaimOutcome]) -> None:
        super().__init__()
        self.outcomes = list(outcomes)

    def claim_route(self, claim: ClaimRequest) -> RouteClaimOutcome:
        self.claims.append(claim)
        return self.outcomes.pop(0)


@dataclass
class _RecordingChunkViews:
    """Reads through to the hub; records every invalidation."""

    hub: FakeHub
    invalidated: list[str] = field(default_factory=list[str])
    unreadable: bool = False

    def get(self, chunk_id: str) -> ChunkState:
        if self.unreadable:
            raise HubClientError("chunk view unreadable")
        return ReadThroughChunkViews(hub=self.hub).get(chunk_id)

    def get_many(self, chunk_ids: Iterable[str]) -> dict[str, ChunkState]:
        return self.hub.chunk_statuses(chunk_ids)

    def prime(self, chunk_ids: Iterable[str]) -> None:
        ReadThroughChunkViews(hub=self.hub).prime(chunk_ids)

    def invalidate(self, chunk_id: str) -> None:
        self.invalidated.append(chunk_id)


def _won(chunk_id: str = "ch_1") -> RouteClaimOutcome:
    return claimed_outcome(chunk_id, make_envelope(chunk_id, "build", node_id="nd_build", choices=_CHOICES))


def _lost(chunk_id: str = "ch_1") -> RouteClaimOutcome:
    return RouteClaimOutcome(conflict=ClaimConflict(chunk_id=chunk_id, held_by_runner_id="r2"))


def _paused(chunk_id: str = "ch_1") -> RouteClaimOutcome:
    return RouteClaimOutcome(denied_paused=PausedDenial(chunk_id=chunk_id, runner_id="r1", detail="runner retired"))


def _not_claimable(chunk_id: str = "ch_1") -> RouteClaimOutcome:
    return RouteClaimOutcome(denied_terminal=TerminalDenial(chunk_id=chunk_id, status="done", detail="chunk is done"))


def _dependency(chunk_id: str = "ch_1") -> RouteClaimOutcome:
    return RouteClaimOutcome(denied_dependency=DependencyDenial(chunk_id=chunk_id, prerequisite_chunk_id="ch_0"))


_NO_FIELDS: dict[str, str] = {}
_INCOMPATIBLE_FIELDS = {"reason": ClaimDenialReason.CAPABILITY, "detail": IncompatibleDenial("", "").detail}


def _incompatible(chunk_id: str = "ch_1") -> RouteClaimOutcome:
    return RouteClaimOutcome(denied_incompatible=IncompatibleDenial(chunk_id=chunk_id, incompatible_runner_id="r1"))


def _setup(
    outcomes: list[RouteClaimOutcome], *, strict: bool = False
) -> tuple[Any, _ScriptedClaimHub, _RecordingChunkViews, Any]:
    """A context whose local brake is engaged, so a won claim's spawn logs its ``via`` and stops."""
    store = make_store("sqlite://")
    hub = _ScriptedClaimHub(outcomes)
    views = _RecordingChunkViews(hub=hub)
    config = LoopConfig(
        runner_name="r1", runner_id=FIXTURE_RUNNER_ID, bindings=serving(), agents=1, queue_strict=strict
    )
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1", "e2": "/ws/e2"}),
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=FakeProbe(),
        config=config,
        chunk_views=views,
    )
    record_local_pause_in_unit(
        store,
        paused=True,
        at=_NOW,
        by="operator",
        report_kind=RUNNER_LOCALLY_PAUSED,
        report_payload=json.dumps({"by": "operator"}),
    )
    return store, hub, views, ctx


def _records(logs: Sequence[MutableMapping[str, Any]], event: str) -> list[MutableMapping[str, Any]]:
    return [record for record in logs if record["event"] == event]


# ReadyQueue.claim_one


@pytest.mark.parametrize(
    ("make_outcome", "strict", "returns", "next_claimed", "released", "loss_log"),
    [
        pytest.param(_won, False, True, "ch_2", False, None, id="won"),
        pytest.param(_lost, False, True, "ch_2", True, ("route claim lost the race", _NO_FIELDS), id="lost"),
        pytest.param(
            _paused,
            False,
            False,
            "ch_2",
            True,
            ("route claim denied — the hub refused this runner", {"detail": "runner retired"}),
            id="paused",
        ),
        pytest.param(
            _not_claimable,
            False,
            True,
            "ch_2",
            True,
            ("route claim denied — chunk not claimable", {"status": "done", "detail": "chunk is done"}),
            id="not-claimable",
        ),
        pytest.param(
            _dependency,
            False,
            True,
            "ch_2",
            True,
            ("route claim denied — unmet prerequisite", _NO_FIELDS),
            id="dependency-pass-over",
        ),
        pytest.param(
            _dependency,
            True,
            False,
            "ch_1",
            True,
            ("route claim denied — unmet prerequisite", _NO_FIELDS),
            id="dependency-strict-holds-head",
        ),
        pytest.param(
            _incompatible,
            False,
            True,
            "ch_2",
            True,
            ("route claim denied — runner incompatible with chunk", _INCOMPATIBLE_FIELDS),
            id="incompatible",
        ),
    ],
)
def test_claim_one_disposes_each_claim_outcome(
    make_outcome: Callable[[], RouteClaimOutcome],
    strict: bool,
    returns: bool,
    next_claimed: str,
    released: bool,
    loss_log: tuple[str, dict[str, str]] | None,
):
    store, hub, views, ctx = _setup([make_outcome(), _lost("ch_2")], strict=strict)
    hub.queue = [
        QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0),
        QueueEntry(chunk_id="ch_2", graph_id="gr_1", position=1),
    ]
    queue = ReadyQueue.peeked(ctx, (fixture_route(),))

    with capture_logs() as logs:
        result = queue.claim_one()

    assert result is returns
    assert store.held_environment_ids() == ([] if released else ["e1"])
    assert views.invalidated == ([] if released else ["ch_1"])
    losses = [r for r in logs if r["event"].startswith("route claim")]
    if loss_log is None:
        assert losses == []
    else:
        message, denial_fields = loss_log
        assert losses == [
            {"event": message, "log_level": "info", "chunk_id": "ch_1", "runner_name": "r1", **denial_fields}
        ]

    queue.claim_one()  # the entry a strict dependency hold keeps is claimed again; any other is gone
    assert hub.claims[1].chunk_id == next_claimed


def test_claim_one_enters_a_won_claim_via_fill():
    _store, hub, _views, ctx = _setup([_won()])
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]

    with capture_logs() as logs:
        ReadyQueue.peeked(ctx, (fixture_route(),)).claim_one()

    assert [r["via"] for r in _records(logs, _SPAWN_SUPPRESSED)] == ["fill"]


def _gated(*, node_id: str = "nd_build", resolved_choice: str | None = None, transitioned: bool = False) -> ChunkState:
    return ChunkState(
        chunk_id="ch_1",
        status=ChunkStatus.RUNNING,
        route_runner_id="r1",
        latest_epoch=2,
        decision=ChunkGate(
            decision_id="dec_1", node_id=node_id, epoch=1, resolved_choice=resolved_choice, transitioned=transitioned
        ),
    )


@pytest.mark.parametrize(
    "view",
    [
        pytest.param(_gated(), id="pending-on-the-node"),
        pytest.param(_gated(resolved_choice="pass"), id="resolved-on-the-node"),
    ],
)
def test_claim_one_leaves_a_node_whose_visit_holds_a_decision_unentered(view: ChunkState):
    store, hub, _views, ctx = _setup([_won()])
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.chunks["ch_1"] = view

    with capture_logs() as logs:
        assert ReadyQueue.peeked(ctx, (fixture_route(),)).claim_one() is True

    assert _records(logs, _SPAWN_SUPPRESSED) == []
    assert store.held_environment_ids() == ["e1"]  # bound, for the held-chunk drive
    assert store.route_token("ch_1") is not None


@pytest.mark.parametrize(
    "view",
    [
        pytest.param(_gated(node_id="nd_other"), id="decision-on-another-node"),
        pytest.param(_gated(resolved_choice="pass", transitioned=True), id="decision-already-transitioned"),
        pytest.param(ChunkState(chunk_id="ch_1", status=ChunkStatus.RUNNING, route_runner_id="r1"), id="no-decision"),
    ],
)
def test_claim_one_enters_a_node_whose_visit_holds_no_decision(view: ChunkState):
    _store, hub, _views, ctx = _setup([_won()])
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.chunks["ch_1"] = view

    with capture_logs() as logs:
        ReadyQueue.peeked(ctx, (fixture_route(),)).claim_one()

    assert [r["via"] for r in _records(logs, _SPAWN_SUPPRESSED)] == ["fill"]


def test_claim_one_leaves_a_won_claim_unentered_when_its_view_is_unreadable():
    store, hub, views, ctx = _setup([_won()])
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    views.unreadable = True

    with capture_logs() as logs:
        ReadyQueue.peeked(ctx, (fixture_route(),)).claim_one()

    assert _records(logs, _SPAWN_SUPPRESSED) == []
    assert store.held_environment_ids() == ["e1"]
    assert store.route_token("ch_1") is not None


# InterruptedClaims.reconcile


def _bound(store: Any, hub: FakeHub, view: ChunkState) -> None:
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    hub.chunks["ch_1"] = replace(view, environments_wanted=1)


def test_reconcile_reclaims_an_unbraked_ready_binding_via_reclaim():
    store, hub, views, ctx = _setup([_won()])
    _bound(store, hub, ChunkState(chunk_id="ch_1", status=ChunkStatus.READY))

    with capture_logs() as logs:
        InterruptedClaims(ctx).reconcile()

    assert [c.environment_ids for c in hub.claims] == [["e1"]]
    assert views.invalidated == ["ch_1"]
    assert [r["via"] for r in _records(logs, _SPAWN_SUPPRESSED)] == ["reclaim"]
    assert store.held_environment_ids() == ["e1"]


def test_reclaim_leaves_a_node_whose_visit_holds_a_decision_unspawned():
    store, hub, views, ctx = _setup([_won()])
    _bound(store, hub, ChunkState(chunk_id="ch_1", status=ChunkStatus.READY))
    bindings = store.bindings_for_chunk("ch_1")
    hub.chunks["ch_1"] = _gated(resolved_choice="pass")

    with capture_logs() as logs:
        InterruptedClaims(ctx).reclaim("ch_1", bindings)

    assert views.invalidated == ["ch_1"]
    assert _records(logs, _SPAWN_SUPPRESSED) == []
    assert store.held_environment_ids() == ["e1"]
    assert store.route_token("ch_1") is not None


def test_reclaim_leaves_a_won_claim_unspawned_when_its_view_is_unreadable():
    store, hub, views, ctx = _setup([_won()])
    _bound(store, hub, ChunkState(chunk_id="ch_1", status=ChunkStatus.READY))
    bindings = store.bindings_for_chunk("ch_1")
    views.unreadable = True

    with capture_logs() as logs:
        InterruptedClaims(ctx).reclaim("ch_1", bindings)

    assert _records(logs, _SPAWN_SUPPRESSED) == []
    assert store.held_environment_ids() == ["e1"]


def test_reconcile_releases_a_reclaim_whose_environment_another_runner_holds_for_the_same_chunk():
    store, hub, _, ctx = _setup([])
    _bound(store, hub, ChunkState(chunk_id="ch_1", status=ChunkStatus.READY))
    other = SqlAlchemyRunnerStore(store.engine, runner_store_errors(), "r_other")
    other.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")

    with capture_logs() as logs:
        InterruptedClaims(ctx).reconcile()

    assert hub.claims == []
    assert store.held_environment_ids() == []
    assert other.held_environment_ids() == ["e1"]
    assert len(_records(logs, "releasing binding held by another runner or chunk")) == 1


@pytest.mark.parametrize(("demand", "released"), [(None, False), (2, True)])
def test_reconcile_ready_binding_requires_known_complete_demand(demand: int | None, released: bool):
    store, hub, views, ctx = _setup([])
    _bound(store, hub, ChunkState(chunk_id="ch_1", status=ChunkStatus.READY))
    hub.chunks["ch_1"] = replace(hub.chunks["ch_1"], environments_wanted=demand)

    InterruptedClaims(ctx).reconcile()

    assert hub.claims == []
    assert store.held_environment_ids() == ([] if released else ["e1"])
    assert ctx.workspaces.provider("ws1").released == (["e1"] if released else [])
    assert views.invalidated == []


def test_reconcile_nonready_without_route_releases_binding():
    store, hub, views, ctx = _setup([])
    _bound(store, hub, ChunkState(chunk_id="ch_1", status=ChunkStatus.NEEDS_HUMAN))

    InterruptedClaims(ctx).reconcile()

    assert store.held_environment_ids() == []
    assert ctx.workspaces.provider("ws1").released == ["e1"]
    assert hub.claims == []
    assert views.invalidated == []


@pytest.mark.parametrize("requeued", [False, True])
def test_reconcile_open_takeover_holds_interrupted_binding(requeued: bool):
    store, hub, views, ctx = _setup([])
    _bound(
        store,
        hub,
        ChunkState(
            chunk_id="ch_1",
            status=ChunkStatus.RUNNING,
            route_runner_id=FIXTURE_RUNNER_ID,
            route_workspace_id="ws1",
            route_environment_ids=["e1"],
            latest_epoch=1,
        ),
    )
    if requeued:
        record_requeue_in_unit(store, chunk_id="ch_1", at=_NOW)
    record_takeover_in_unit(
        store,
        takeover_id="takeover",
        chunk_id="ch_1",
        lease_id=None,
        workdir="/ws/e1",
        fence_epoch=None,
        opened_at=_NOW,
        session=SessionReference("cc", "session"),
    )
    InterruptedClaims(ctx).reconcile()

    assert store.held_environment_ids() == ["e1"]
    assert ctx.workspaces.provider("ws1").released == []
    assert hub.claims == []
    assert views.invalidated == []


@pytest.mark.parametrize(
    ("view", "requeued", "braked"),
    [
        pytest.param(ChunkState(chunk_id="ch_1", status=ChunkStatus.READY), False, True, id="braked-ready"),
        pytest.param(
            ChunkState(
                chunk_id="ch_1",
                status=ChunkStatus.RUNNING,
                route_runner_id="r1",
                pause=ChunkPause(by="operator", set_at="2026-07-13T12:00:00Z"),
            ),
            True,
            False,
            id="requeued-ours-but-paused",
        ),
    ],
)
def test_reconcile_holds_a_binding_without_claiming(view: ChunkState, requeued: bool, braked: bool):
    store, hub, views, ctx = _setup([])
    _bound(store, hub, view)
    if requeued:
        record_requeue_in_unit(store, chunk_id="ch_1", at=_NOW)

    with capture_logs() as logs:
        InterruptedClaims(ctx).reconcile(braked=braked)

    assert hub.claims == []
    assert store.held_environment_ids() == ["e1"]
    assert views.invalidated == []
    assert _records(logs, _SPAWN_SUPPRESSED) == []


@pytest.mark.parametrize(
    ("make_outcome", "message", "denial_fields"),
    [
        pytest.param(
            _paused,
            "interrupted claim denied — the hub refused this runner",
            {"detail": "runner retired"},
            id="paused",
        ),
        pytest.param(_lost, "interrupted claim not won — releasing binding", {}, id="lost"),
        pytest.param(
            _not_claimable,
            "interrupted claim not won — releasing binding",
            {"status": "done", "detail": "chunk is done"},
            id="not-claimable",
        ),
        pytest.param(_dependency, "interrupted claim not won — releasing binding", {}, id="dependency"),
        pytest.param(
            _incompatible, "interrupted claim not won — releasing binding", _INCOMPATIBLE_FIELDS, id="incompatible"
        ),
    ],
)
def test_reconcile_releases_a_reclaim_that_is_not_won(
    make_outcome: Callable[[], RouteClaimOutcome], message: str, denial_fields: dict[str, str]
):
    store, hub, views, ctx = _setup([make_outcome()])
    _bound(store, hub, ChunkState(chunk_id="ch_1", status=ChunkStatus.READY))

    with capture_logs() as logs:
        InterruptedClaims(ctx).reconcile()

    assert len(hub.claims) == 1
    assert store.held_environment_ids() == []
    assert views.invalidated == []
    assert _records(logs, message) == [{"event": message, "log_level": "info", "chunk_id": "ch_1", **denial_fields}]
