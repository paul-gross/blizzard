"""A lease whose scratch path holds a directory it does not own escalates alone, naming the directory, and the same
pass still advances a second lease — at the restart resume, a dormant wake and the judge."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from tests.support.runner_fakes import (
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    SqlAlchemyRunnerStore,
    make_context,
    make_envelope,
    make_store,
    make_stores,
)
from tests.support.runner_mint import new_mint
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.fact_kinds import ESCALATION_RECORDED
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.lifecycle.resume_intents import ResumeIntents
from winter_fleet.runner.loop.context import LoopContext
from winter_fleet.runner.loop.steps import Advance, Resume
from winter_fleet.runner.node_steps.chunk_state import ChunkState
from winter_fleet.runner.process.internal.worker_scratch_dirs import WorkerScratchDirs
from winter_fleet.runner.process.worker_scratch import ScratchOwnershipMismatchError

_NOW = datetime(2026, 7, 13, 12, 0, 0, tzinfo=UTC)
_CHOICES = [("pass", "meets criteria"), ("fail", "does not")]
_REFUSED = "ch_refused"
_SIBLING = "ch_sibling"
_FOREIGN = Path("/scratch/r-abcd/l-refu")


@dataclass(frozen=True)
class _MismatchedScratch(WorkerScratchDirs):
    """Refuses the ``_REFUSED`` chunk's lease as a directory with another inode would."""

    def ensure(self, lease_id: str) -> str:
        if lease_id == f"lease_{_REFUSED}":
            raise ScratchOwnershipMismatchError(_FOREIGN)
        return ""


def _seed_spawned(store: SqlAlchemyRunnerStore, chunk_id: str, *, env: str) -> str:
    lease_id = f"lease_{chunk_id}"
    store.record_mint(
        new_mint(
            NewLease(
                lease_id=lease_id,
                chunk_id=chunk_id,
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
                epoch=1,
                retries_max=2,
                created_at=_NOW,
            )
        )
    )
    store.record_spawn(
        lease_id,
        pid=100,
        process_start_time="start-100",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, f"sess-{chunk_id}"),
        spawned_at=_NOW,
        pgid=100,
    )
    store.record_binding(chunk_id=chunk_id, environment_id=env, workdir=f"/ws/{env}", bound_at=_NOW, workspace_id="ws1")
    return lease_id


def _rig(tmp_path: Path) -> tuple[SqlAlchemyRunnerStore, FakeHub, FakeHarness, LoopContext]:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    hub = FakeHub()
    harness = FakeHarness(
        handle=WorkerHandle(session_id="sess-new", pid=200, process_start_time="start-200", pgid=200),
        verdict="pass",
        judge_output="pass",
    )
    harness.resume_pid = 300
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1", "e2": "/ws/e2"}),
        harness=harness,
        probe=FakeProbe(alive=set()),
        clock=FixedClock(_NOW),
        worker_scratch=_MismatchedScratch("/scratch", "rn_1111ABCD"),
    )
    return store, hub, harness, ctx


def _running(hub: FakeHub) -> None:
    for chunk_id, env in ((_REFUSED, "e1"), (_SIBLING, "e2")):
        hub.chunks[chunk_id] = ChunkState(
            chunk_id=chunk_id,
            status=ChunkStatus.RUNNING,
            route_runner_id="r1",
            route_workspace_id="ws1",
            route_environment_ids=[env],
            latest_epoch=1,
        )


def _assert_escalated_naming_the_directory(store: SqlAlchemyRunnerStore) -> None:
    assert store.active_lease_for_chunk(_REFUSED) is None
    escalation = store.open_escalation_for_chunk(_REFUSED)
    assert escalation is not None
    recorded = [b for b in store.pending_outbound() if b.kind == ESCALATION_RECORDED and b.chunk_id == _REFUSED]
    assert len(recorded) == 1
    assert str(_FOREIGN) in json.loads(recorded[0].payload)["detail"]
    assert store.resume_intent_lease_ids() == set()


def test_a_restart_resume_escalates_the_mismatched_lease_and_the_other_intent_still_resumes(tmp_path: Path) -> None:
    store, hub, _harness, ctx = _rig(tmp_path)
    _seed_spawned(store, _REFUSED, env="e1")
    sibling = _seed_spawned(store, _SIBLING, env="e2")
    _running(hub)
    ResumeIntents(make_stores(store)).mark_graceful(now=_NOW)

    Resume(ctx).run()  # must not raise

    _assert_escalated_naming_the_directory(store)
    resumed = store.active_lease(sibling)
    assert resumed is not None and resumed.pid == 300


def test_an_unpause_wake_escalates_the_mismatched_lease_and_a_sibling_wakes_in_the_same_pass(tmp_path: Path) -> None:
    store, hub, _harness, ctx = _rig(tmp_path)
    for chunk_id, env in ((_REFUSED, "e1"), (_SIBLING, "e2")):
        lease_id = _seed_spawned(store, chunk_id, env=env)
        store.record_pause_park(lease_id=lease_id, chunk_id=chunk_id, parked_at=_NOW)
    _running(hub)

    Advance(ctx).run()  # must not raise

    _assert_escalated_naming_the_directory(store)
    woken = store.active_lease_for_chunk(_SIBLING)
    assert woken is not None and woken.pid == 300


def test_a_judge_launch_escalates_the_mismatched_lease_and_a_sibling_is_judged_in_the_same_pass(
    tmp_path: Path,
) -> None:
    store, hub, harness, ctx = _rig(tmp_path)
    for chunk_id, env in ((_REFUSED, "e1"), (_SIBLING, "e2")):
        _seed_spawned(store, chunk_id, env=env)
        hub.envelopes[chunk_id] = make_envelope(chunk_id, "build", node_id="nd_build", choices=_CHOICES)

    Advance(ctx).run()  # must not raise

    _assert_escalated_naming_the_directory(store)
    assert [judged[1] for judged in harness.judged] == [f"sess-{_SIBLING}"]
