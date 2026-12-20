"""A local open takeover whose chunk the hub has since ended.

The open-takeover fact authorizes a resumed session's worker verbs, so a chunk
the hub ends mid-takeover must not leave that authorization standing forever.
``Pull._reconcile_takeovers`` folds into PULL — the same shape as
``_reconcile_escalations`` (#292) — the second, no-person-drives closer."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from tests.support.runner_fakes import (
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    SqlAlchemyRunnerStore,
    make_context,
    make_store,
)
from tests.support.runner_mint import new_mint
from tests.support.takeover_unit import record_takeover_in_unit
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.loop.context import LoopContext
from winter_fleet.runner.loop.steps import Pull
from winter_fleet.runner.node_steps.chunk_state import ChunkState

_NOW = datetime(2026, 7, 24, 12, 0, 0, tzinfo=UTC)
_HANDLE = WorkerHandle(session_id="sess-a", pid=100, process_start_time="start-100", pgid=100)


def _store(tmp_path: Path) -> SqlAlchemyRunnerStore:
    return make_store(f"sqlite:///{tmp_path / 'runner.db'}")


def _seed_taken_over(
    store: SqlAlchemyRunnerStore, *, chunk: str = "ch_1", lease: str = "lease_1", epoch: int = 1, at: datetime = _NOW
) -> None:
    """A lease minted, closed ``escalated``, then taken over — the needs-human-under-
    takeover shape a stranded operator session leaves behind."""
    store.record_mint(
        new_mint(
            NewLease(
                lease_id=lease,
                chunk_id=chunk,
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
                epoch=epoch,
                retries_max=2,
                created_at=at,
            )
        )
    )
    store.record_spawn(
        lease,
        pid=100,
        process_start_time="start-100",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=at,
    )
    store.record_closure(lease_id=lease, chunk_id=chunk, node_id="nd_build", reason="escalated", closed_at=at)
    record_takeover_in_unit(
        store,
        takeover_id=f"tko_{lease}",
        chunk_id=chunk,
        lease_id=lease,
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        workdir="/ws/e1",
        fence_epoch=None,
        opened_at=at,
    )


def _chunk(chunk: str = "ch_1", *, status: ChunkStatus) -> ChunkState:
    return ChunkState(
        chunk_id=chunk,
        status=status,
        latest_epoch=1,
        route_runner_id="r1",
    )


def _ctx(store: SqlAlchemyRunnerStore, hub: FakeHub, *, clock: FixedClock | None = None) -> LoopContext:
    return make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_HANDLE, verdict=None),
        probe=FakeProbe(alive=set()),
        clock=clock,
    )


def test_pull_closes_a_takeover_the_hub_stopped(tmp_path: Path):
    store = _store(tmp_path)
    _seed_taken_over(store)
    hub = FakeHub()
    hub.chunks["ch_1"] = _chunk(status=ChunkStatus.STOPPED)
    assert store.open_takeover_chunk_ids() == {"ch_1"}

    Pull(_ctx(store, hub, clock=FixedClock(_NOW + timedelta(minutes=5)))).run()

    assert store.open_takeover_chunk_ids() == set()
    assert store.open_takeover_for_chunk("ch_1") is None


def test_pull_closes_a_takeover_whose_chunk_the_hub_landed(tmp_path: Path):
    store = _store(tmp_path)
    _seed_taken_over(store)
    hub = FakeHub()
    hub.chunks["ch_1"] = _chunk(status=ChunkStatus.DONE)

    Pull(_ctx(store, hub, clock=FixedClock(_NOW + timedelta(minutes=5)))).run()

    assert store.open_takeover_for_chunk("ch_1") is None


def test_pull_leaves_a_takeover_the_hub_still_holds(tmp_path: Path):
    store = _store(tmp_path)
    _seed_taken_over(store)
    hub = FakeHub()
    hub.chunks["ch_1"] = _chunk(status=ChunkStatus.NEEDS_HUMAN)

    Pull(_ctx(store, hub, clock=FixedClock(_NOW + timedelta(minutes=5)))).run()

    assert store.open_takeover_for_chunk("ch_1") is not None


def test_an_unreachable_hub_leaves_the_takeover_open(tmp_path: Path):
    store = _store(tmp_path)
    _seed_taken_over(store)
    hub = FakeHub()
    hub.down = True

    Pull(_ctx(store, hub, clock=FixedClock(_NOW + timedelta(minutes=5)))).run()

    assert store.open_takeover_for_chunk("ch_1") is not None


def test_a_chunk_the_hub_does_not_know_is_not_a_resolution(tmp_path: Path):
    store = _store(tmp_path)
    _seed_taken_over(store)
    hub = FakeHub()
    hub.not_found.add("ch_1")

    Pull(_ctx(store, hub, clock=FixedClock(_NOW + timedelta(minutes=5)))).run()

    assert store.open_takeover_for_chunk("ch_1") is not None
