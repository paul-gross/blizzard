"""Runner operational-event emission — the failure funnel.

Every surfaced attempt failure emits ONE ``event.recorded`` at ``Attempt.fail`` —
retry→``warning``, escalate→``critical``, abandon→``info``, paused-defer→nothing. Each
captured command failure emits a ``warning`` ``command-failed``; some catches RE-RAISE.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TypedDict, Unpack

import pytest

from tests.support.declaration_seeds import seed_git_commit_declaration
from tests.support.liveness_cutoffs import HUNG_AFTER
from tests.support.runner_fakes import (
    FakeCheckRunner,
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    FakeWorktreeGit,
    SqlAlchemyRunnerStore,
    claimed_outcome,
    make_context,
    make_envelope,
    make_store,
)
from tests.support.runner_mint import new_mint
from tests.support.takeover_unit import record_local_pause_in_unit
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.fact_kinds import ESCALATION_RECORDED, EVENT_RECORDED, LEASE_MINTED
from winter_fleet.runner.environments.workspaces import IWorkspaces
from winter_fleet.runner.environments.worktree import WorktreeGitError
from winter_fleet.runner.events.broker import EventBroker
from winter_fleet.runner.harness.adapter import HarnessSpawnError, PendingWorkerHandle, WorkerHandle, WorkerPreamble
from winter_fleet.runner.harness.capability_snapshot import HarnessVersionCache
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.harness.session_settings import SessionSettings
from winter_fleet.runner.hub.chunk_status_cache import IChunkViews
from winter_fleet.runner.hub.client import QueueEntry
from winter_fleet.runner.hub.held_token import HubTokenHolder
from winter_fleet.runner.hub.identity import IdentityVerdictHolder
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.loop.context import LoopConfig, ResolvedSubscription
from winter_fleet.runner.loop.steps import Advance, Fill, Reap
from winter_fleet.runner.node_steps.chunk_state import ChunkState
from winter_fleet.runner.node_steps.envelope import Envelope
from winter_fleet.runner.process.internal.worker_scratch_dirs import WorkerScratchDirs

_NOW = datetime(2026, 7, 13, 12, 0, 0, tzinfo=UTC)
_ALIVE = (100, "start-100")
_HANDLE = WorkerHandle(session_id="sess-a", pid=100, process_start_time="start-100", pgid=100)


class _ContextFields(TypedDict, total=False):
    worktree_git: FakeWorktreeGit | None
    check_runner: FakeCheckRunner | None
    clock: FixedClock | None
    config: LoopConfig | None
    events: EventBroker | None
    subscriptions: tuple[ResolvedSubscription, ...]
    chunk_views: IChunkViews | None
    harness_versions: HarnessVersionCache | None
    worker_scratch: WorkerScratchDirs | None
    registered: bool
    identity_verdict: IdentityVerdictHolder | None
    hub_token: HubTokenHolder | None
    workspaces: IWorkspaces | None
    spawn_root: str | None
    workspace_prompt: str


def _store(tmp_path: Path):
    return make_store(f"sqlite:///{tmp_path / 'runner.db'}")


def _seed_lease(
    store: SqlAlchemyRunnerStore, *, retries_max: int, chunk: str = "ch_1", lease: str = "lease_1", epoch: int = 1
):
    """A build lease already spawned into env e1, with a configurable retry budget."""
    store.record_mint(
        new_mint(
            NewLease(
                lease_id=lease,
                chunk_id=chunk,
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
                epoch=epoch,
                retries_max=retries_max,
                created_at=_NOW,
            )
        )
    )
    store.record_spawn(
        lease,
        pid=100,
        process_start_time="start-100",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
    )
    store.record_binding(chunk_id=chunk, environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")


def _events(store: SqlAlchemyRunnerStore):
    return [json.loads(b.payload) for b in store.pending_outbound() if b.kind == EVENT_RECORDED]


def _dead_worker_ctx(store: SqlAlchemyRunnerStore, **kwargs: Unpack[_ContextFields]):
    """A context whose worker is dead (empty alive set) and whose judgement is verdict-less
    — driving ADVANCE into ``Attempt.fail(via="advance")`` on its collect pass (the second
    ``Advance().run()`` after the launch/collect split)."""
    hub = FakeHub()
    hub.envelopes = {"ch_1": make_envelope("ch_1", "build", node_id="nd_build", choices=[("pass", "ok")])}
    return make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_HANDLE, verdict=None),  # no parseable <Choice> -> failure
        probe=FakeProbe(),  # empty alive set -> worker dead
        **kwargs,
    )


# --- the Attempt.fail funnel ------------------------------------- #


def test_retry_branch_emits_a_warning_attempt_failed(tmp_path: Path):
    store = _store(tmp_path)
    _seed_lease(store, retries_max=2)  # retried=0 < 2 -> retry
    ctx = _dead_worker_ctx(store)
    Advance(ctx).run()  # launches the detached elicitation
    Advance(ctx).run()  # collects it — the fake pid reads dead by default

    events = _events(store)
    assert len(events) == 1
    ev = events[0]
    assert (ev["severity"], ev["kind"]) == ("warning", "attempt-failed")
    assert ev["chunk_id"] == "ch_1"
    assert ev["node_name"] == "build"
    assert ev["detail"]["via"] == "advance"
    # The retry also mints a fresh lease — the event rode atomically alongside the closure.
    assert LEASE_MINTED in {b.kind for b in store.pending_outbound()}


def test_escalate_branch_emits_a_critical_worker_lost(tmp_path: Path):
    store = _store(tmp_path)
    _seed_lease(store, retries_max=0)  # retried=0, not < 0 -> escalate
    ctx = _dead_worker_ctx(store)
    Advance(ctx).run()  # launches the detached elicitation
    Advance(ctx).run()  # collects it — the fake pid reads dead by default

    events = _events(store)
    assert len(events) == 1
    assert (events[0]["severity"], events[0]["kind"]) == ("critical", "worker-lost")
    # ...alongside the escalation.recorded fact the escalate branch already buffered.
    assert ESCALATION_RECORDED in {b.kind for b in store.pending_outbound()}


def test_locally_paused_defer_emits_nothing(tmp_path: Path):
    store = _store(tmp_path)
    _seed_lease(store, retries_max=0)  # would escalate...
    record_local_pause_in_unit(
        store, paused=True, at=_NOW, by="operator", report_kind="runner.locally_paused", report_payload="{}"
    )
    Advance(_dead_worker_ctx(store)).run()

    # ...but the locally-paused defer surfaces nothing (and no escalation either).
    assert _events(store) == []
    assert ESCALATION_RECORDED not in {b.kind for b in store.pending_outbound()}


def test_reap_stalled_but_alive_worker_emits_via_reap(tmp_path: Path):
    """The other stall path (AC#7): a hung-but-live worker whose heartbeat went stale is
    reaped as a failure via REAP's `is_heartbeat_stale` branch — surfaced within one
    liveness window (the clock is one threshold + a margin past its last beat)."""
    store = _store(tmp_path)
    _seed_lease(store, retries_max=2)
    store.record_heartbeat(lease_id="lease_1", beat_at=_NOW)
    later = _NOW + HUNG_AFTER + timedelta(minutes=5)
    hub = FakeHub()
    hub.envelopes = {"ch_1": make_envelope("ch_1", "build", node_id="nd_build", choices=[("pass", "ok")])}
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=FakeProbe(alive={_ALIVE}),  # pid still alive — hung, not dead
        clock=FixedClock(later),
    )

    Reap(ctx).run()

    events = _events(store)
    assert len(events) == 1
    assert (events[0]["severity"], events[0]["kind"]) == ("warning", "attempt-failed")
    assert events[0]["detail"]["via"] == "reap"


def test_reassign_abandon_branch_emits_an_info_attempt_abandoned(tmp_path: Path):
    """The abandon branch (SF-6): retries exhausted AND the hub now routes the chunk
    elsewhere → `info` `attempt-abandoned`, emitted in `Attempt.fail` itself, not the
    shared `Attempt.abandon` (which RESUME/PULL detach also reach and stays silent)."""
    store = _store(tmp_path)
    _seed_lease(store, retries_max=0)  # exhausted -> the reassign check runs
    hub = FakeHub()
    hub.envelopes = {"ch_1": make_envelope("ch_1", "build", node_id="nd_build", choices=[("pass", "ok")])}
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_HANDLE, verdict=None),
        probe=FakeProbe(),
    )

    Advance(ctx).run()  # launches the detached elicitation
    # Reassign after launch: a continuation cannot start against another runner's route.
    hub.chunks["ch_1"] = ChunkState(
        chunk_id="ch_1",
        status=ChunkStatus.RUNNING,
        latest_epoch=1,
        route_runner_id="r2",
        route_id="route_other",
        route_workspace_id="ws2",
        route_environment_ids=["e2"],
    )
    Advance(ctx).run()  # collects it — the fake pid reads dead by default

    events = _events(store)
    assert len(events) == 1
    assert (events[0]["severity"], events[0]["kind"]) == ("info", "attempt-abandoned")
    # No escalation — an abandon is not a needs-human hand-off.
    assert ESCALATION_RECORDED not in {b.kind for b in store.pending_outbound()}


def test_at_most_once_a_second_tick_emits_no_duplicate(tmp_path: Path):
    """At-most-once is structural: `Attempt.fail` runs once per attempt (it closes the
    lease), so a second ADVANCE over the now-closed lease emits nothing more (AC#7)."""
    store = _store(tmp_path)
    _seed_lease(store, retries_max=0)  # escalate — no fresh lease to re-fail
    ctx = _dead_worker_ctx(store)

    Advance(ctx).run()  # launches the detached elicitation
    Advance(ctx).run()  # collects it — the attempt is closed/escalated here
    Advance(ctx).run()  # nothing left to fail — no in-flight elicitation, no exited worker

    assert len(_events(store)) == 1


# --- per-adapter command failures --------------------------------- #


def test_env_prep_failure_emits_a_command_failed(tmp_path: Path):
    store = _store(tmp_path)
    hub = FakeHub()
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}, prepare_fail=True),
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=FakeProbe(),
    )
    Fill(ctx).run()

    events = _events(store)
    assert len(events) == 1
    assert (events[0]["severity"], events[0]["kind"]) == ("warning", "command-failed")
    assert events[0]["chunk_id"] == "ch_1"
    assert events[0]["lease_id"] is None  # no lease yet — the chunk was never claimed
    assert "checkout-base" in events[0]["detail"]["command"]  # the failing step
    assert "reset step failed" in events[0]["detail"]["stderr_tail"]


class _VerifyFailsWorktreeGit(FakeWorktreeGit):
    """A worktree git whose verify always raises — the catch site that never re-raises."""

    def verify(self, origin_url: str, branch: str, commit: str) -> bool:
        raise WorktreeGitError("git ls-remote origin feat/x failed: remote rejected (no SSH_AUTH_SOCK)")


def test_git_verify_failure_emits_a_command_failed_and_continues(tmp_path: Path):
    """A verify failure is informational only: a read-only re-derivation
    opens no unsafe window, so it is never re-raised — the declaration is simply
    dropped and ADVANCE proceeds into its ordinary verdict-less-exit failure path."""
    store = _store(tmp_path)
    _seed_lease(store, retries_max=2)
    seed_git_commit_declaration(
        store,
        lease_id="lease_1",
        chunk_id="ch_1",
        node_id="nd_build",
        epoch=1,
        environment_id="e1",
        repo="toy-api",
        branch="feat/x",
        commit="abc",
        declared_at=_NOW,
    )
    wt = _VerifyFailsWorktreeGit()
    ctx = _dead_worker_ctx(store, worktree_git=wt)

    Advance(ctx).run()  # no exception — a read-only verify failure never crash-loops the tick
    Advance(ctx).run()  # collects the detached elicitation — the fake pid reads dead by default

    events = _events(store)
    assert [(e["severity"], e["kind"]) for e in events] == [
        ("warning", "command-failed"),
        ("warning", "attempt-failed"),
    ]
    assert events[0]["chunk_id"] == "ch_1"
    assert "SSH_AUTH_SOCK" in events[0]["detail"]["stderr_tail"]


class _SpawnFailsHarness(FakeHarness):
    """A harness whose spawn fails to launch — the catch site that re-raises."""

    def spawn(
        self,
        envelope: Envelope,
        preamble: WorkerPreamble,
        session_hint: str | None,
        resume_from: str | None = None,
        *,
        model: str | None = None,
        effort: str | None = None,
        compaction_window: str | None = None,
        session_settings: SessionSettings | None = None,
    ) -> PendingWorkerHandle:
        raise HarnessSpawnError("failed to spawn claude in /ws/e1: [Errno 2] No such file or directory")


def test_spawn_launch_failure_emits_a_command_failed_and_reraises(tmp_path: Path):
    store = _store(tmp_path)
    hub = FakeHub()
    env = make_envelope("ch_1", "build", node_id="nd_build", choices=[("pass", "ok")])
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = claimed_outcome("ch_1", env)
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=_SpawnFailsHarness(handle=_HANDLE, verdict="pass"),
        probe=FakeProbe(),
    )

    with pytest.raises(HarnessSpawnError):  # re-raised — no worker started, retries next tick
        Fill(ctx).run()

    events = _events(store)
    assert len(events) == 1
    assert (events[0]["severity"], events[0]["kind"]) == ("warning", "command-failed")
    assert "No such file" in events[0]["detail"]["stderr_tail"]
