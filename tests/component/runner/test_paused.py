"""The runner adheres to the hub's pause brake — loop component tier.

The declarative pause brake lives at the hub; the runner reads it on PULL, mirrors it
to its store, and FILL adheres: paused = no new claims, in-flight chunks run on. When
the hub is unreachable the runner keeps its last-mirrored directive. Driven against a
real (tmp sqlite) runner store with fakes standing in only at the seams."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from structlog.testing import capture_logs

from tests.support.liveness_cutoffs import HUNG_AFTER
from tests.support.paused import (
    _CHOICES,  # pyright: ignore[reportPrivateUsage]
    _HANDLE,  # pyright: ignore[reportPrivateUsage]
    _NOW,  # pyright: ignore[reportPrivateUsage]
    _ceiling_config,  # pyright: ignore[reportPrivateUsage]
    _pause_locally,  # pyright: ignore[reportPrivateUsage]
    _record_usage,  # pyright: ignore[reportPrivateUsage]
    _running_chunk,  # pyright: ignore[reportPrivateUsage]
    _seed_running_lease,  # pyright: ignore[reportPrivateUsage]
    _store,  # pyright: ignore[reportPrivateUsage]
)
from tests.support.runner_fakes import (
    FIXTURE_RUNNER_ID,
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    SqlAlchemyRunnerStore,
    claimed_outcome,
    make_context,
    make_envelope,
    make_stores,
    runner_store_errors,
    serving,
    single_workspace,
)
from tests.support.runner_mint import new_mint
from tests.support.runner_units import pause_service_over
from tests.support.takeover_unit import record_ask_in_unit
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.fact_kinds import (
    ANSWER_DELIVERED,
    ESCALATION_RECORDED,
    LEASE_MINTED,
    RUNNER_LOCALLY_PAUSED,
    RUNNER_LOCALLY_RESUMED,
)
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.foundation.node_steps import ApplyOutcome
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.harness.usage import UsageLimit
from winter_fleet.runner.hub.client import (
    HubClientError,
    HubQuestion,
    PausedDenial,
    QueueEntry,
    RouteClaimOutcome,
    TerminalDenial,
)
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.lifecycle.dormant import DormantSession
from winter_fleet.runner.lifecycle.resume_intents import ResumeIntents
from winter_fleet.runner.lifecycle.usage_limit import mark_and_park_worker
from winter_fleet.runner.loop.context import LoopConfig, LoopContext, ResolvedSubscription
from winter_fleet.runner.loop.steps import Advance, Fill, Pull, Reap, Resume, SpendCeiling
from winter_fleet.runner.loop.tick import tick
from winter_fleet.runner.node_steps.chunk_state import ChunkPause, ChunkState
from winter_fleet.runner.node_steps.submissions import ApplyReply
from winter_fleet.runner.throttle.pause import LocalBrake, PauseService
from winter_fleet.runner.throttle.usage_limits import FloorClear
from winter_fleet.runner.transactions import RunnerReadTransaction


class _BlipOnceHub(FakeHub):
    """A ``FakeHub`` whose ownership check raises once, then serves normally.

    ``FakeHub.down`` is all-or-nothing, which cannot express RESUME's ownership check
    failing while ADVANCE's envelope fetch, a moment later, succeeds."""

    def __init__(self) -> None:
        super().__init__()
        self.get_chunk_calls = 0

    def chunk_statuses(self, chunk_ids: Iterable[str]) -> dict[str, ChunkState]:
        self.get_chunk_calls += 1
        if self.get_chunk_calls == 2:
            raise HubClientError("transient blip during the ownership check")
        return super().chunk_statuses(chunk_ids)


def _ctx_with_a_claimable_chunk(tmp_path: Path, *, paused: bool):
    store = _store(tmp_path)
    hub = FakeHub()
    hub.paused = paused
    env = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = claimed_outcome("ch_1", env)
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=FakeProbe(),
    )
    return ctx, hub, store


def test_pull_mirrors_the_hub_pause_brake_and_registers(tmp_path: Path):
    ctx, hub, store = _ctx_with_a_claimable_chunk(tmp_path, paused=True)
    Pull(ctx).run()
    # PULL registered the runner (liveness heartbeat) and mirrored the brake locally.
    assert hub.registered == [("r1", "ws1")]
    assert store.hub_paused() is True


def test_pull_reports_the_configured_env_capacity(tmp_path: Path):
    """PULL's registration (the heartbeat) carries the runner's env-pool size so
    the board's slot bar has a `total`; a changed pool converges on the next pull."""
    ctx, hub, _store = _ctx_with_a_claimable_chunk(tmp_path, paused=False)

    # The capacity is the runner's own workspace's provider's; a changed pool converges on the next pull.
    Pull(replace(ctx, workspaces=single_workspace(FakeProvider({f"e{i}": f"/ws/e{i}" for i in range(4)})))).run()
    assert hub.registered_capacities == [4]

    Pull(replace(ctx, workspaces=single_workspace(FakeProvider({f"e{i}": f"/ws/e{i}" for i in range(6)})))).run()
    assert hub.registered_capacities == [4, 6]


def test_fill_claims_nothing_while_paused(tmp_path: Path):
    ctx, hub, store = _ctx_with_a_claimable_chunk(tmp_path, paused=True)
    Pull(ctx).run()  # mirror paused=True
    Fill(ctx).run()
    # No claim was attempted and no lease was minted — the queue is untouched.
    assert hub.claims == []
    assert store.list_active_leases() == []


def test_fill_claims_again_after_resume(tmp_path: Path):
    ctx, hub, store = _ctx_with_a_claimable_chunk(tmp_path, paused=True)
    Pull(ctx).run()
    Fill(ctx).run()
    assert store.list_active_leases() == []

    # The operator resumes the runner; the next PULL mirrors it and FILL claims.
    hub.paused = False
    Pull(ctx).run()
    Fill(ctx).run()
    assert len(hub.claims) == 1
    assert len(store.list_active_leases()) == 1


def test_in_flight_chunk_runs_on_while_paused(tmp_path: Path):
    """Pausing stops new claims; an already-claimed chunk is untouched by FILL."""
    ctx, hub, store = _ctx_with_a_claimable_chunk(tmp_path, paused=False)
    Pull(ctx).run()
    Fill(ctx).run()  # claims ch_1
    assert len(store.list_active_leases()) == 1

    # Now pause; FILL must not tear down or re-claim — the in-flight lease persists.
    hub.paused = True
    Pull(ctx).run()
    Fill(ctx).run()
    assert len(store.list_active_leases()) == 1


def test_unreachable_hub_keeps_last_mirrored_brake(tmp_path: Path):
    ctx, hub, store = _ctx_with_a_claimable_chunk(tmp_path, paused=True)
    Pull(ctx).run()  # mirror paused=True
    assert store.hub_paused() is True

    # The hub goes unreachable; PULL cannot refresh, so the last-known brake holds.
    hub.down = True
    Pull(ctx).run()
    assert store.hub_paused() is True
    Fill(ctx).run()
    assert hub.claims == []  # still adhering to the last directive


def test_fill_claims_nothing_while_locally_paused(tmp_path: Path):
    ctx, hub, store = _ctx_with_a_claimable_chunk(tmp_path, paused=False)
    Pull(ctx).run()  # the hub's brake is off — only the local one stops this claim
    _pause_locally(store, ctx, paused=True)
    Fill(ctx).run()
    assert hub.claims == []
    assert store.list_active_leases() == []


def test_fill_claims_again_after_a_local_start(tmp_path: Path):
    ctx, hub, store = _ctx_with_a_claimable_chunk(tmp_path, paused=False)
    Pull(ctx).run()
    _pause_locally(store, ctx, paused=True)
    Fill(ctx).run()
    assert hub.claims == []

    # Facts append and the flag derives from the newest — no row is mutated.
    _pause_locally(store, ctx, paused=False)
    Fill(ctx).run()
    assert len(hub.claims) == 1
    assert len(store.list_active_leases()) == 1


def test_a_local_start_does_not_clear_the_hubs_brake(tmp_path: Path):
    """Each brake is cleared only on the surface that set it — the OR still holds."""
    ctx, hub, store = _ctx_with_a_claimable_chunk(tmp_path, paused=True)
    Pull(ctx).run()  # mirror the hub's brake on
    _pause_locally(store, ctx, paused=False)
    Fill(ctx).run()
    # Locally started, but the hub still says paused — so nothing is claimed.
    assert store.local_paused() is False
    assert store.hub_paused() is True
    assert hub.claims == []


def test_in_flight_chunk_runs_on_while_locally_paused(tmp_path: Path):
    """Pausing drains rather than kills — the same contract the hub's brake honors."""
    store = _store(tmp_path)
    hub = FakeHub()
    hub.paused = False
    env = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id="gr_1", position=0)]
    hub.claim_outcome = claimed_outcome("ch_1", env)
    probe = FakeProbe()
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=probe,
    )
    Pull(ctx).run()
    Fill(ctx).run()
    assert len(store.list_active_leases()) == 1

    _pause_locally(store, ctx, paused=True)
    Fill(ctx).run()
    assert len(store.list_active_leases()) == 1  # untouched — only new claims stop
    assert probe.killed == []  # a live worker already running is not killed


def _seed_exited_lease(store: SqlAlchemyRunnerStore):
    """A build lease spawned into env e1; the worker has already exited (no probe entry)."""
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_1",
                chunk_id="ch_1",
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
        "lease_1",
        pid=100,
        process_start_time="start-100",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
    )
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")


def _answered_question(question_id: str = "qn_1") -> HubQuestion:
    return HubQuestion(
        question_id=question_id,
        chunk_id="ch_1",
        runner_id="r1",
        epoch=1,
        question="Which API?",
        asked_at="t",
        answered=True,
        answer="rest",
        answered_by="alice",
        answered_at="t2",
    )


def test_restart_resume_suppressed_while_locally_paused(tmp_path: Path):
    store = _store(tmp_path)
    _seed_running_lease(store)
    ResumeIntents(make_stores(store)).mark_graceful(now=_NOW)

    hub = FakeHub()
    hub.chunks["ch_1"] = _running_chunk()
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    harness.resume_pid = 4321
    # RESUME's precondition is a lease whose worker is dead; pid 100 is not in the
    # alive set, matching what RESUME actually recovers.
    probe = FakeProbe(alive={(4321, "start-4321")})
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=probe)
    _pause_locally(store, ctx, paused=True)

    Resume(ctx).run()

    # Suppressed before the kill: no survivor killed, no resume delivered, the intent stays open.
    assert probe.killed == []
    assert harness.resumed == []
    assert store.resume_intent_lease_ids() == {"lease_1"}
    lease = store.active_lease("lease_1")
    assert lease is not None and lease.pid == 100  # untouched

    # Unpause; RESUME re-asks the same open intent and resumes it.
    _pause_locally(store, ctx, paused=False)
    Resume(ctx).run()

    assert harness.resumed == [
        ("/ws/e1", "sess-a", "# The supervisor restarted; continue your task where you left off.")
    ]
    assert store.resume_intent_lease_ids() == set()


def test_restart_resume_suppressed_then_advance_does_not_judge_or_spawn(tmp_path: Path):
    """A suppressed restart-resume must not leak the lease to ADVANCE,
    which would otherwise spawn a harness process and judge a killed worker as done."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    ResumeIntents(make_stores(store)).mark_graceful(now=_NOW)

    hub = FakeHub()
    hub.chunks["ch_1"] = _running_chunk()
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)
    harness = FakeHarness(handle=_HANDLE, verdict="pass", resume_process_start_time="start-4321")
    harness.resume_pid = 4321
    # The restart-stranded worker (pid 100) is dead; pid 4321 reads alive once resumed,
    # so the post-unpause pass finds a running worker, not another exit to judge.
    probe = FakeProbe(alive={(4321, "start-4321")})
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=probe)
    _pause_locally(store, ctx, paused=True)

    Resume(ctx).run()
    Advance(ctx).run()

    # No process was spawned by either step, and no verdict was elicited from the killed
    # session — the lease is left exactly as it was, waiting for RESUME to re-attach it.
    assert harness.resumed == []
    assert harness.judged == []
    assert probe.killed == []
    assert store.resume_intent_lease_ids() == {"lease_1"}
    lease = store.active_lease("lease_1")  # still active — a closed lease would read None here
    assert lease is not None and lease.pid == 100
    assert [f for f in store.pending_outbound() if f.kind == "completion.submitted"] == []

    # Unpause; RESUME re-attaches it in place, then ADVANCE leaves the now-live worker alone.
    _pause_locally(store, ctx, paused=False)
    Resume(ctx).run()
    Advance(ctx).run()

    assert harness.resumed == [
        ("/ws/e1", "sess-a", "# The supervisor restarted; continue your task where you left off.")
    ]
    assert harness.judged == []  # the resumed worker (pid 4321) reads as alive — still running
    assert store.resume_intent_lease_ids() == set()
    lease = store.active_lease("lease_1")
    assert lease is not None and lease.pid == 4321


def test_answer_resume_suppressed_while_locally_paused(tmp_path: Path):
    store = _store(tmp_path)
    _seed_exited_lease(store)
    record_ask_in_unit(
        store,
        lease_id="lease_1",
        chunk_id="ch_1",
        question_id="qn_1",
        question="Q",
        options=[],
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        asked_at=_NOW,
    )
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="qn_1", parked_at=_NOW)

    hub = FakeHub()
    hub.questions["qn_1"] = _answered_question()
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    harness.resume_pid = 4321
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=FakeProbe())
    _pause_locally(store, ctx, paused=True)

    Advance(ctx).run()

    # Suppressed before the poll: nothing resumed, the park stays open, no answer.delivered.
    assert harness.resumed == []
    assert store.parked_lease_ids() == {"lease_1"}
    assert [f for f in store.pending_outbound() if f.kind == ANSWER_DELIVERED] == []

    # Unpause; ADVANCE re-polls the same open park and resumes it around the answer.
    _pause_locally(store, ctx, paused=False)
    Advance(ctx).run()

    assert harness.resumed == [("/ws/e1", "sess-a", "# Answer from alice. Continue.\nrest")]
    assert store.parked_lease_ids() == set()
    assert [f for f in store.pending_outbound() if f.kind == ANSWER_DELIVERED]


def test_exited_worker_judgement_suppressed_while_locally_paused(tmp_path: Path):
    """ADVANCE's judgement resume is the fourth spawn primitive: a
    worker that exits naturally while paused must not be judged, since judging it
    resumes its session headlessly."""
    store = _store(tmp_path)
    _seed_exited_lease(store)  # no resume intent — a plain, already-exited worker

    hub = FakeHub()
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=FakeProbe())
    _pause_locally(store, ctx, paused=True)

    Advance(ctx).run()

    # Suppressed before the judge call: no verdict elicited, no completion buffered, the
    # lease is left exactly as it was.
    assert harness.judged == []
    assert [f for f in store.pending_outbound() if f.kind == "completion.submitted"] == []
    lease = store.active_lease("lease_1")
    assert lease is not None and lease.pid == 100

    # Unpause; ADVANCE re-drives the same exited worker and judges it this time.
    _pause_locally(store, ctx, paused=False)
    Advance(ctx).run()  # launches the detached elicitation
    Advance(ctx).run()  # collects it — the fake pid reads dead by default

    assert len(harness.judged) == 1
    assert [f for f in store.pending_outbound() if f.kind == "completion.submitted"]


def test_apply_response_next_spawn_suppressed_then_entered_by_advance_at_unpause(tmp_path: Path):
    store = _store(tmp_path)
    _seed_running_lease(store)
    hub = FakeHub()
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)
    next_env = make_envelope("ch_1", "review", node_id="nd_review", choices=_CHOICES)
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.NEXT, next_envelope=next_env)]
    harness = FakeHarness(
        handle=WorkerHandle(session_id="sess-b", pid=200, process_start_time="start-200", pgid=200), verdict="pass"
    )
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=FakeProbe())

    Advance(ctx).run()  # the worker exited -> launches the detached elicitation
    Advance(ctx).run()  # collects it -> buffers the completion
    _pause_locally(store, ctx, paused=True)
    Pull(ctx).run()  # flushes the completion; the apply-response's next-node spawn is suppressed

    # The old attempt still closes normally — only the fresh spawn is suppressed, leaving
    # the chunk in the shape of an interrupted claim: a live binding, no active lease.
    assert store.active_lease_for_chunk("ch_1") is None
    assert harness.spawns == []
    assert store.held_environment_ids() == ["e1"]

    # Unpause; the hub already moved to a newer epoch, so FILL leaves the node entry to
    # ADVANCE's held-chunk drive — no deferred-spawn state was needed.
    _pause_locally(store, ctx, paused=False)
    hub.chunks["ch_1"] = ChunkState(
        chunk_id="ch_1",
        status=ChunkStatus.RUNNING,
        latest_epoch=2,
        route_runner_id="r1",
        route_workspace_id="ws1",
        route_environment_ids=["e1"],
    )
    hub.envelopes["ch_1"] = next_env
    Fill(ctx).run()
    assert harness.spawns == []
    Advance(ctx).run()

    assert len(harness.spawns) == 1
    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.node_name == "review"


def test_hub_paused_only_restart_resume_still_spawns(tmp_path: Path):
    """The mirror image: hub brake on, local brake off — restart-resume is unaffected."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    ResumeIntents(make_stores(store)).mark_graceful(now=_NOW)

    hub = FakeHub()
    hub.paused = True
    hub.chunks["ch_1"] = _running_chunk()
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    harness.resume_pid = 4321
    # Pid 100 is dead — RESUME's actual precondition; 4321 reads alive once resumed.
    probe = FakeProbe(alive={(4321, "start-4321")})
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=probe)
    Pull(ctx).run()  # mirror the hub brake on; the local brake stays untouched
    assert store.hub_paused() is True
    assert store.local_paused() is False

    Resume(ctx).run()

    assert harness.resumed == [
        ("/ws/e1", "sess-a", "# The supervisor restarted; continue your task where you left off.")
    ]
    lease = store.active_lease("lease_1")
    assert lease is not None and lease.pid == 4321


def test_hub_paused_only_requeue_still_spawns(tmp_path: Path):
    """The mirror image: hub brake on, local brake off — a requeue respawn is unaffected."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    hub = FakeHub()
    hub.paused = True
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)
    harness = FakeHarness(
        handle=WorkerHandle(session_id="sess-b", pid=201, process_start_time="start-201", pgid=201), verdict=None
    )
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=FakeProbe())
    Pull(ctx).run()  # mirror the hub brake on; the local brake stays untouched
    assert store.hub_paused() is True
    assert store.local_paused() is False

    Advance(ctx).run()  # launches the detached elicitation
    Advance(ctx).run()  # collects it — no parseable verdict -> failure -> requeue in place

    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.epoch == 2  # a fresh attempt was spawned
    assert store.attempt_count("ch_1", "nd_build") == 2


def test_suppression_logged_once_per_lease_per_tick_per_site(tmp_path: Path):
    store = _store(tmp_path)
    _seed_running_lease(store, chunk="ch_1", lease="lease_1")
    _seed_running_lease(store, chunk="ch_2", lease="lease_2", pid=101, start="start-101", session="sess-b")
    ResumeIntents(make_stores(store)).mark_graceful(now=_NOW)

    hub = FakeHub()
    hub.chunks["ch_1"] = _running_chunk("ch_1")
    hub.chunks["ch_2"] = _running_chunk("ch_2")
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    # Both original workers are dead — RESUME's actual precondition.
    probe = FakeProbe(alive=set())
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=probe)
    _pause_locally(store, ctx, paused=True)

    with capture_logs() as logs:
        Resume(ctx).run()

    suppressed = [entry for entry in logs if entry["event"] == "spawn suppressed — locally paused"]
    assert len(suppressed) == 2  # one line per lease this tick — no dedupe state, no repeats
    by_lease = {entry["lease_id"]: entry for entry in suppressed}
    assert by_lease.keys() == {"lease_1", "lease_2"}
    for entry in suppressed:
        assert entry["via"] == "resume"
        assert entry["runner_name"] == "r1"
        assert entry["chunk_id"] == by_lease[entry["lease_id"]]["chunk_id"]


def _seed_orphan_lease(
    store: SqlAlchemyRunnerStore, *, chunk: str = "ch_1", lease: str = "lease_1", retries_max: int = 2, epoch: int = 1
):
    """A lease minted at FILL but never spawned (no pid/session) — REAP's orphan case."""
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
    store.record_binding(chunk_id=chunk, environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")


def test_reap_orphan_requeue_respawn_suppressed_then_adopted_at_unpause(tmp_path: Path):
    """REAP's orphan case reaps and requeues as always; only the respawn is suppressed,
    leaving the chunk shaped like an interrupted claim that FILL adopts once unpaused."""
    store = _store(tmp_path)
    _seed_orphan_lease(store)
    hub = FakeHub()
    hub.chunks["ch_1"] = replace(_running_chunk("ch_1"), route_id="route_1")
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)
    harness = FakeHarness(
        handle=WorkerHandle(session_id="sess-b", pid=202, process_start_time="start-202", pgid=202), verdict="pass"
    )
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=FakeProbe())
    _pause_locally(store, ctx, paused=True)

    Reap(ctx).run()

    # Reaped and requeued as always, but the requeue's respawn is suppressed: the old
    # lease is closed and the chunk holds its binding with no active lease.
    assert store.active_lease("lease_1") is None
    assert store.active_lease_for_chunk("ch_1") is None
    assert store.attempt_count("ch_1", "nd_build") == 1
    assert [(f.kind, f.lease_id) for f in store.pending_outbound() if f.kind == LEASE_MINTED] == [
        (LEASE_MINTED, "lease_1")
    ]
    assert store.held_environment_ids() == ["e1"]

    # Unpause; FILL's reconcile pass sees the same shape a crashed FILL would
    # leave and adopts it — no deferred-spawn state was needed.
    _pause_locally(store, ctx, paused=False)
    hub.chunks["ch_1"] = _running_chunk("ch_1")
    Fill(ctx).run()

    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.pid == 202


def test_hub_paused_only_reap_still_requeues(tmp_path: Path):
    """The mirror image: hub brake on, local brake off — REAP reaps/requeues as today."""
    store = _store(tmp_path)
    _seed_orphan_lease(store)
    hub = FakeHub()
    hub.chunks["ch_1"] = replace(_running_chunk("ch_1"), route_id="route_1")
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)
    harness = FakeHarness(
        handle=WorkerHandle(session_id="sess-b", pid=202, process_start_time="start-202", pgid=202), verdict="pass"
    )
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=FakeProbe())
    store.set_hub_paused(paused=True, at=_NOW)  # mirrors what PULL would mirror
    assert store.hub_paused() is True
    assert store.local_paused() is False

    Reap(ctx).run()

    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.lease_id != "lease_1"  # a fresh lease replaced the orphan
    assert lease.pid == 202


def test_reap_orphan_at_exhausted_retries_defers_escalation_while_locally_paused(tmp_path: Path):
    """REAP's orphan case reaches `Attempt.fail` even while paused,
    and an exhausted budget lands on the escalate branch, where the deferral lives."""
    store = _store(tmp_path)
    _seed_orphan_lease(store, retries_max=0)  # exhausted on the very first attempt
    hub = FakeHub()
    hub.chunks["ch_1"] = replace(_running_chunk("ch_1"), route_id="route_1")
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)
    harness = FakeHarness(
        handle=WorkerHandle(session_id="sess-b", pid=202, process_start_time="start-202", pgid=202), verdict="pass"
    )
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=FakeProbe())
    _pause_locally(store, ctx, paused=True)

    Reap(ctx).run()

    # No closure, no escalation: the orphan lease waits exactly as it was, its retry
    # budget unmoved.
    lease = store.active_lease("lease_1")
    assert lease is not None and lease.pid is None
    assert store.attempt_count("ch_1", "nd_build") == 1
    assert [f for f in store.pending_outbound() if f.kind == ESCALATION_RECORDED] == []

    # Unpause; the next REAP escalates it exactly as it would have.
    _pause_locally(store, ctx, paused=False)
    Reap(ctx).run()

    assert store.active_lease("lease_1") is None  # closed — escalated, not requeued
    assert [f for f in store.pending_outbound() if f.kind == ESCALATION_RECORDED]


def test_reap_at_exhausted_retries_does_not_escalate_while_locally_paused(tmp_path: Path):
    store = _store(tmp_path)
    hub = FakeHub()
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)  # retries_max=2
    provider = FakeProvider({"e1": "/ws/e1"})
    # Two verdict-less exits requeue in place, leaving attempt 3 with the retry budget
    # exhausted: REAP reaping it next would ordinarily escalate.
    for i in range(1, 3):
        handle = WorkerHandle(session_id=f"sess-{i}", pid=300 + i, process_start_time=f"start-{i}", pgid=300 + i)
        harness = FakeHarness(handle=handle, verdict=None)
        ctx = make_context(store, hub=hub, provider=provider, harness=harness, probe=FakeProbe())
        if i == 1:
            _seed_running_lease(store, pid=300, start="start-0")
        Advance(ctx).run()  # launches the detached elicitation
        Advance(ctx).run()  # collects it — verdict-less -> fails -> retries in place

    exhausted = store.active_lease_for_chunk("ch_1")
    assert exhausted is not None and exhausted.pid is not None and exhausted.process_start_time is not None
    store.record_heartbeat(lease_id=exhausted.lease_id, beat_at=_NOW)
    later = _NOW + HUNG_AFTER + timedelta(minutes=5)
    probe = FakeProbe(alive={(exhausted.pid, exhausted.process_start_time)})
    ctx = make_context(
        store,
        hub=hub,
        provider=provider,
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=probe,
        clock=FixedClock(later),
    )
    _pause_locally(store, ctx, paused=True)

    with capture_logs() as logs:
        Reap(ctx).run()

    assert probe.killed == []  # reap never reached this lease — no best-effort kill either
    survivor = store.active_lease_for_chunk("ch_1")
    assert survivor is not None and survivor.lease_id == exhausted.lease_id
    assert store.attempt_count("ch_1", "nd_build") == 3  # unmoved — no requeue, no escalation
    assert [f for f in store.pending_outbound() if f.kind == ESCALATION_RECORDED] == []

    # The deferral is not silent — one line, naming the runner and how
    # many leases it held off on this tick.
    deferred = [entry for entry in logs if entry["event"] == "reap deferred — locally paused"]
    assert len(deferred) == 1
    assert deferred[0]["runner_name"] == "r1"
    assert deferred[0]["count"] == 1


def test_full_tick_while_locally_paused_spawns_no_process_by_any_path(tmp_path: Path):
    """Driven as a full tick (REAP -> RESUME -> PULL -> FILL -> ADVANCE), not hand-picked
    steps. Hub brake off: the local brake alone must stop all four spawn primitives."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    ResumeIntents(make_stores(store)).mark_graceful(now=_NOW)

    hub = FakeHub()
    hub.paused = False  # the hub's brake is off — the local brake is the only one on
    hub.chunks["ch_1"] = _running_chunk()
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)
    # A claimable chunk in the queue too, so FILL's own gate is exercised by the same pass
    # (capacity is not what stops it: bindings=serving(), agents=2 with one lease held).
    hub.queue = [QueueEntry(chunk_id="ch_2", graph_id="gr_1", position=0)]
    ch_2_env = make_envelope("ch_2", "build", node_id="nd_build", choices=_CHOICES)
    hub.claim_outcome = claimed_outcome("ch_2", ch_2_env)
    hub.envelopes["ch_2"] = ch_2_env
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    # The restart-stranded worker (pid 100) is dead — RESUME's real precondition, and the
    # exact shape ADVANCE's exited-worker judge selects on.
    probe = FakeProbe()
    ctx = make_context(
        store,
        hub=hub,
        # A second free env, so nothing but the brake can explain FILL not claiming ch_2.
        provider=FakeProvider({"e1": "/ws/e1", "e2": "/ws/e2"}),
        harness=harness,
        probe=probe,
        config=LoopConfig(runner_name="r1", runner_id=FIXTURE_RUNNER_ID, bindings=serving(), agents=2),
    )
    _pause_locally(store, ctx, paused=True)

    tick(ctx)

    # No harness process started by ANY path — fresh spawn, restart-resume, answer-resume,
    # or the judgement resume.
    assert harness.spawns == []
    assert harness.judged == []
    assert harness.resumed == []
    assert probe.killed == []  # and nothing killed: a pause is not a drain
    # The chunk does not transition on a phantom verdict, and the session is not consumed.
    assert hub.completions == []
    assert [f for f in store.pending_outbound() if f.kind == "completion.submitted"] == []
    assert [f for f in store.pending_outbound() if f.kind == ESCALATION_RECORDED] == []
    assert store.attempt_count("ch_1", "nd_build") == 1  # unmoved — no retry burned
    # The lease is left exactly as it was, still RESUME's to own.
    assert store.resume_intent_lease_ids() == {"lease_1"}
    lease = store.active_lease("lease_1")
    assert lease is not None and lease.pid == 100 and lease.session_id == "sess-a"
    assert hub.claims == []  # FILL claimed nothing either

    # Unpause; the very next full tick re-drives all of it — RESUME re-attaches the marked
    # lease in place and FILL claims the waiting chunk. Nothing was lost, only deferred.
    _pause_locally(store, ctx, paused=False)
    tick(ctx)

    assert harness.resumed == [
        ("/ws/e1", "sess-a", "# The supervisor restarted; continue your task where you left off.")
    ]
    assert store.resume_intent_lease_ids() == set()
    resumed = store.active_lease("lease_1")
    assert resumed is not None and resumed.pid == 4321
    assert len(hub.claims) == 1  # FILL is claiming again


def test_advance_does_not_judge_a_lease_resume_left_open_after_a_hub_blip(tmp_path: Path):
    """ADVANCE's resume-intent skip is a general correctness rule, not a pause artifact,
    proven here with no pause anywhere: a transient hub blip leaves an intent open on a
    dead-pid lease that only the resume-intent skip stops from being judged."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    ResumeIntents(make_stores(store)).mark_graceful(now=_NOW)

    hub = _BlipOnceHub()
    hub.chunks["ch_1"] = _running_chunk()
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    probe = FakeProbe()  # pid 100 dead — RESUME's precondition
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=probe)
    # Deliberately no pause of either kind.

    Resume(ctx).run()

    # The blip hit the ownership check: nothing resumed, the intent stays open.
    assert harness.resumed == []
    assert store.resume_intent_lease_ids() == {"lease_1"}

    Advance(ctx).run()

    # The hub is reachable again, so ADVANCE's own envelope fetch succeeds — the skip, not
    # a hub error, is what has to stop the judgement here.
    assert harness.judged == []
    assert [f for f in store.pending_outbound() if f.kind == "completion.submitted"] == []
    assert store.attempt_count("ch_1", "nd_build") == 1  # no verdict-less failure either
    lease = store.active_lease("lease_1")
    assert lease is not None and lease.pid == 100

    # The next tick's RESUME re-asks the same open intent and re-attaches it in place.
    Resume(ctx).run()

    assert harness.resumed == [
        ("/ws/e1", "sess-a", "# The supervisor restarted; continue your task where you left off.")
    ]
    assert store.resume_intent_lease_ids() == set()


def test_pull_rejection_at_exhausted_retries_defers_escalation_while_locally_paused(tmp_path: Path):
    """The escalate gate's third `Attempt.fail` caller: a completion
    buffered just before pause flushes during it, the hub rejects it as stale, and the
    exhausted budget must not open the escalate door while paused."""
    store = _store(tmp_path)
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_1",
                chunk_id="ch_1",
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
                epoch=1,
                retries_max=0,  # exhausted on the first attempt — a rejection escalates
                created_at=_NOW,
            )
        )
    )
    store.record_spawn(
        "lease_1",
        pid=100,
        process_start_time="start-100",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
    )
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")

    hub = FakeHub()
    hub.chunks["ch_1"] = _running_chunk()  # still ours — not the reassigned/detached branch
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)
    # Two rejections: one for the flush during the pause, one for the flush after it.
    hub.apply_responses = [
        ApplyReply(outcome=ApplyOutcome.FAILURE, detail="stale epoch — fenced"),
        ApplyReply(outcome=ApplyOutcome.FAILURE, detail="stale epoch — fenced"),
    ]
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=FakeProbe())

    Advance(ctx).run()  # launches the detached elicitation
    Advance(ctx).run()  # collects it — judged, completion buffered (not paused yet)
    assert [f for f in store.pending_outbound() if f.kind == "completion.submitted"]

    _pause_locally(store, ctx, paused=True)
    Pull(ctx).run()  # flushes it; the hub rejects; the exhausted budget reaches the escalate branch

    # The one-way door stayed shut: nothing handed to a human, the lease left open.
    assert [f for f in store.pending_outbound() if f.kind == ESCALATION_RECORDED] == []
    lease = store.active_lease("lease_1")
    assert lease is not None and lease.lease_id == "lease_1"  # not closed

    # Unpause; the deferral self-drives to the same end — ADVANCE re-judges the still-exited
    # worker, PULL re-flushes, the hub rejects again, and this time it escalates.
    _pause_locally(store, ctx, paused=False)
    Advance(ctx).run()  # launches a fresh elicitation for the still-exited worker
    Advance(ctx).run()  # collects it — completion buffered again
    Pull(ctx).run()

    assert [f for f in store.pending_outbound() if f.kind == ESCALATION_RECORDED]
    assert store.active_lease("lease_1") is None  # closed — escalated


def test_a_chunk_paused_on_a_locally_paused_runner_resumes_for_neither_brake_alone(tmp_path: Path):
    """The two brakes are independent authorities: the chunk resumes only
    when both clear. `_kill_and_park_paused` is ungated (a kill is not a spawn);
    `_resume_if_unpaused` is gated, since its resume is a real spawn primitive."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    probe = FakeProbe(alive={(100, "start-100")}, groups_alive={100})  # a live worker for the pause to interrupt
    hub = FakeHub()
    hub.paused = False  # the hub's *runner* brake (D-043) is off — not the lever under test
    hub.chunks["ch_1"] = ChunkState(
        chunk_id="ch_1",
        status=ChunkStatus.PAUSED,
        latest_epoch=1,
        route_runner_id="r1",
        pause=ChunkPause(by="operator", set_at="2026-07-13T12:00:00Z"),
    )
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=probe)
    _pause_locally(store, ctx, paused=True)

    tick(ctx)

    # The hub's instruction about this chunk is honored despite the local brake: interrupted, parked.
    assert probe.interrupted_groups == [100] and probe.killed_groups == []
    assert store.pause_parked_lease_ids() == {"lease_1"}
    assert store.active_lease("lease_1") is not None  # and the claim is kept, as ever
    probe.alive, probe.groups_alive = set(), set()  # the worker exits on its SIGINT

    # Brake 1 clears: the operator resumes the CHUNK, but the runner is still locally paused.
    hub.chunks["ch_1"] = _running_chunk()
    tick(ctx)

    assert harness.resumed == []  # the local brake still forbids the spawn
    # The gate sits above the fact: a suppressed resume writes nothing, so the park stays open
    # and the next tick re-asks it cleanly.
    assert store.pause_parked_lease_ids() == {"lease_1"}

    # The other order proves independence rather than luck: re-pause the chunk, clear the LOCAL
    # brake instead, and it must still not resume.
    hub.chunks["ch_1"] = ChunkState(
        chunk_id="ch_1",
        status=ChunkStatus.PAUSED,
        latest_epoch=1,
        route_runner_id="r1",
        pause=ChunkPause(by="operator", set_at="2026-07-13T12:05:00Z"),
    )
    _pause_locally(store, ctx, paused=False)
    tick(ctx)

    assert harness.resumed == []  # the chunk's own pause forbids it now
    assert store.pause_parked_lease_ids() == {"lease_1"}

    # Both clear: the session resumes in place — same lease, epoch and session, no retry burned.
    hub.chunks["ch_1"] = _running_chunk()
    tick(ctx)

    assert harness.resumed == [
        ("/ws/e1", "sess-a", "# The operator resumed this chunk; continue your task where you left off.")
    ]
    assert store.pause_parked_lease_ids() == set()
    lease = store.active_lease("lease_1")
    assert lease is not None and lease.epoch == 1 and lease.session_id == "sess-a" and lease.pid == 4321
    assert store.attempt_count("ch_1", "nd_build") == 1


def test_fill_stops_on_hub_denial_in_the_tick_window_race(tmp_path: Path):
    """The tick-window gap closes: the hub pauses after PULL last mirrored
    ``paused=False`` but before FILL's claim lands, and the hub refuses it anyway."""
    ctx, hub, store = _ctx_with_a_claimable_chunk(tmp_path, paused=False)
    Pull(ctx).run()  # mirrors paused=False — the runner has not yet observed the pause
    assert store.hub_paused() is False

    # The pause lands at the hub in the window between this PULL and FILL's claim.
    hub.claim_outcome = RouteClaimOutcome(denied_paused=PausedDenial(chunk_id="ch_1", runner_id="r1"))

    Fill(ctx).run()

    assert len(hub.claims) == 1  # local cache said "go" — the claim was actually attempted
    assert store.list_active_leases() == []  # but the hub refused it
    assert store.held_environment_ids() == []  # the binding was released, not left dangling


def test_fill_denial_logs_distinctly_from_a_race_conflict(tmp_path: Path):
    ctx, hub, _store = _ctx_with_a_claimable_chunk(tmp_path, paused=False)
    Pull(ctx).run()
    hub.claim_outcome = RouteClaimOutcome(denied_paused=PausedDenial(chunk_id="ch_1", runner_id="r1"))

    with capture_logs() as logs:
        Fill(ctx).run()

    denied = [e for e in logs if e["event"] == "route claim denied — the hub refused this runner"]
    lost_race = [e for e in logs if e["event"] == "route claim lost the race"]
    assert len(denied) == 1
    assert denied[0]["chunk_id"] == "ch_1"
    assert denied[0]["runner_name"] == "r1"
    assert denied[0]["detail"] == "runner is paused at the hub"
    assert lost_race == []  # the two outcomes are logged legibly apart, not conflated


@pytest.mark.parametrize(
    ("outcome", "event", "fields"),
    [
        (
            RouteClaimOutcome(
                denied_paused=PausedDenial(
                    chunk_id="ch_1", runner_id="r1", detail="runner r1 is not registered at the hub"
                )
            ),
            "route claim denied — the hub refused this runner",
            {"detail": "runner r1 is not registered at the hub"},
        ),
        (
            RouteClaimOutcome(
                denied_terminal=TerminalDenial(
                    chunk_id="ch_1", status="not_ready", detail="chunk ch_1 is not ready (status not_ready)"
                )
            ),
            "route claim denied — chunk not claimable",
            {"status": "not_ready", "detail": "chunk ch_1 is not ready (status not_ready)"},
        ),
        (
            RouteClaimOutcome(denied_terminal=TerminalDenial(chunk_id="ch_1", status="done")),
            "route claim denied — chunk not claimable",
            {"status": "done", "detail": "chunk is terminal"},
        ),
    ],
    ids=["unregistered", "not-ready", "ended"],
)
def test_fill_denial_logs_what_the_hub_refused(
    tmp_path: Path, outcome: RouteClaimOutcome, event: str, fields: dict[str, str]
):
    """Each refusal logs the hub's own status and detail, so an unregistered runner or a not-ready
    chunk never reads as a paused runner or an ended chunk."""
    ctx, hub, _store = _ctx_with_a_claimable_chunk(tmp_path, paused=False)
    Pull(ctx).run()
    hub.claim_outcome = outcome

    with capture_logs() as logs:
        Fill(ctx).run()

    denied = [e for e in logs if e["event"] == event]
    assert len(denied) == 1
    assert {key: denied[0][key] for key in fields} == fields


def _limited_ctx(
    store: SqlAlchemyRunnerStore,
    harness: FakeHarness,
    *,
    clock: FixedClock | None = None,
    subscription: str | None = None,
) -> LoopContext:
    hub = FakeHub()
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)
    subscriptions = (
        (
            ResolvedSubscription(
                slug=subscription,
                name="Anthropic",
                provider="anthropic",
                sample_interval_seconds=60,
                unconfirmed_grace_seconds=3600,
                assumed_reset_seconds=1800,
            ),
        )
        if subscription is not None
        else ()
    )
    return make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=harness,
        probe=FakeProbe(),
        clock=clock if clock is not None else FixedClock(_NOW),
        config=LoopConfig(runner_name="r1", runner_id="", bindings=serving(), subscription=subscription),
        subscriptions=subscriptions,
    )


def _clear_runner_floor(store: SqlAlchemyRunnerStore, at: datetime) -> None:
    store.record_floor_clear(FloorClear(cleared_at=at, by="operator"))


def _exhausted_sample(
    store: SqlAlchemyRunnerStore, *, sampled_at: datetime, resets_at: datetime, payload: bool = True
) -> None:
    window = {"window": "5h", "utilization_pct": 100.0, "resets_at": resets_at.isoformat(), "window_seconds": 18000}
    store.record_external_usage_attempt(
        slug="anthropic",
        sampled_at=sampled_at,
        payload=json.dumps({"windows": [window]}) if payload else None,
        report_kind="",
        report_payload="",
    )


def test_usage_limited_worker_generation_marks_the_runner_and_parks_no_brake_no_retry_no_epoch(tmp_path: Path):
    """A usage-limited worker of a runner naming no subscription marks the runner itself — no brake, no judgement,
    no retry."""
    store = _store(tmp_path)
    _seed_exited_lease(store)  # no resume intent, no elicitation — a plain exited worker
    limit = UsageLimit(resets_at=_NOW + timedelta(hours=2), detail="You've hit your session limit")
    harness = FakeHarness(handle=_HANDLE, verdict="pass", usage_limit=limit)
    ctx = _limited_ctx(store, harness)

    Advance(ctx).run()

    assert store.local_paused() is False
    assert [f for f in store.pending_outbound() if f.kind == RUNNER_LOCALLY_PAUSED] == []
    mark = store.latest_usage_limit_mark()
    assert mark is not None
    assert (mark.marked_at, mark.resets_at, mark.harness_id, mark.detail) == (
        _NOW,
        _NOW + timedelta(hours=2),
        CLAUDE_CODE_HARNESS_ID,
        limit.detail,
    )
    assert (mark.lease_id, mark.epoch, mark.generation, mark.invocation_kind) == ("lease_1", 1, 1, "worker")
    assert (mark.window, mark.window_resets_at) == (None, None)  # no sample places it
    assert harness.judged == []  # never judged — a usage limit is not a verdict to elicit
    assert [f for f in store.pending_outbound() if f.kind == "completion.submitted"] == []
    assert store.pause_parked_lease_ids() == {"lease_1"}
    assert store.attempt_count("ch_1", "nd_build") == 1  # no retry consumed
    lease = store.active_lease("lease_1")
    assert lease is not None and lease.epoch == 1 and lease.session_id == "sess-a"  # unmoved


def test_usage_limited_worker_generation_logs_the_harnesss_own_detail(tmp_path: Path):
    """Keep the harness's free-text detail in the park log."""
    store = _store(tmp_path)
    _seed_exited_lease(store)
    limit = UsageLimit(resets_at=None, detail="You've hit your session limit · resets 5:40pm")
    ctx = _limited_ctx(store, FakeHarness(handle=_HANDLE, verdict="pass", usage_limit=limit))

    with capture_logs() as logs:
        Advance(ctx).run()

    warnings = [e for e in logs if "worker generation parked" in e["event"]]
    assert len(warnings) == 1
    assert warnings[0]["detail"] == limit.detail


def test_a_spenders_mark_lands_on_its_subscription_holding_the_window_the_harness_named(tmp_path: Path):
    """A runner spending a subscription marks the subscription, not itself, holding the window whose reset in the
    newest sample at or before the mark is the harness's, to the minute — a failed sample never masking it."""
    store = _store(tmp_path)
    _seed_exited_lease(store)
    window_reset = _NOW + timedelta(hours=3)
    _exhausted_sample(store, sampled_at=_NOW - timedelta(minutes=5), resets_at=window_reset)
    _exhausted_sample(store, sampled_at=_NOW, resets_at=window_reset, payload=False)
    named = window_reset + timedelta(seconds=17)  # the same minute
    harness = FakeHarness(handle=_HANDLE, verdict="pass", usage_limit=UsageLimit(resets_at=named, detail="limited"))
    ctx = _limited_ctx(store, harness, subscription="anthropic")

    Advance(ctx).run()

    assert store.latest_usage_limit_mark() is None
    mark = ctx.host_stores.usage_limits.latest_usage_limit_mark("anthropic")
    assert mark is not None
    assert (mark.resets_at, mark.window, mark.window_resets_at) == (named, "5h", window_reset)
    assert store.local_paused() is False
    assert store.pause_parked_lease_ids() == {"lease_1"}


def test_a_mark_naming_a_reset_no_window_carries_holds_no_window(tmp_path: Path):
    store = _store(tmp_path)
    _seed_exited_lease(store)
    _exhausted_sample(store, sampled_at=_NOW - timedelta(minutes=5), resets_at=_NOW + timedelta(hours=3))
    limit = UsageLimit(resets_at=_NOW + timedelta(hours=1), detail="limited")
    ctx = _limited_ctx(store, FakeHarness(handle=_HANDLE, verdict="pass", usage_limit=limit), subscription="anthropic")

    Advance(ctx).run()

    mark = ctx.host_stores.usage_limits.latest_usage_limit_mark("anthropic")
    assert mark is not None and (mark.window, mark.window_resets_at) == (None, None)


def test_usage_limited_judge_elicitation_marks_and_parks(tmp_path: Path):
    """A usage-limited judge leaves its elicitation record for unpause to distinguish
    a judge-side park from a worker-side one, without spending an attempt."""
    store = _store(tmp_path)
    _seed_exited_lease(store)
    limit = UsageLimit(resets_at=None, detail="You've hit your session limit")
    # 1st classify call: the worker's own, must read unlimited so the judge launches; 2nd: the judge's.
    harness = FakeHarness(handle=_HANDLE, verdict="pass", usage_limit=limit, usage_limit_from_call=2)
    ctx = _limited_ctx(store, harness)

    Advance(ctx).run()  # launches the detached elicitation — not usage-limited yet
    assert store.in_flight_elicitation("lease_1", 1) is not None
    assert store.latest_usage_limit_mark() is None

    Advance(ctx).run()  # collects it — the fake judge pid reads dead by default

    mark = store.latest_usage_limit_mark()
    assert mark is not None and mark.invocation_kind == "judge" and mark.resets_at is None
    assert store.local_paused() is False
    assert store.in_flight_elicitation("lease_1", 1) is not None  # left standing, not cleared
    assert [f for f in store.pending_outbound() if f.kind == "completion.submitted"] == []
    assert store.pause_parked_lease_ids() == {"lease_1"}
    assert store.attempt_count("ch_1", "nd_build") == 1  # no retry consumed


def test_usage_limited_judge_park_relaunches_a_fresh_elicitation_once_the_floor_opens(tmp_path: Path):
    """A judge-side park elicits a fresh verdict once its floor opens, not a worker wake."""
    store = _store(tmp_path)
    _seed_exited_lease(store)
    limit = UsageLimit(resets_at=None, detail="You've hit your session limit")
    harness = FakeHarness(handle=_HANDLE, verdict="pass", usage_limit=limit, usage_limit_from_call=2)
    ctx = _limited_ctx(store, harness)

    Advance(ctx).run()  # launches the detached elicitation — not usage-limited yet
    Advance(ctx).run()  # collects it — usage-limited, parks with the record left standing
    assert store.latest_usage_limit_mark() is not None
    assert len(harness.judged) == 1  # the first (limited) elicitation launch

    Advance(ctx).run()  # still held — re-polled, nothing changes
    assert harness.resumed == []
    assert len(harness.judged) == 1

    # The harness recovered: a resumed classify call must read unlimited now.
    harness.usage_limit = None
    _clear_runner_floor(store, _NOW)
    Advance(ctx).run()  # the floor opened — re-runs Judgement, launching a fresh elicitation

    assert harness.resumed == []  # never the plain worker wake — nothing left to "continue"
    assert len(harness.judged) == 2  # a fresh elicitation, not a relaunch of the stale one
    assert store.pause_parked_lease_ids() == set()
    lease = store.active_lease("lease_1")
    assert lease is not None and lease.epoch == 1 and lease.session_id == "sess-a"  # unmoved

    Advance(ctx).run()  # collects the fresh elicitation — a real verdict this time

    completions = [f for f in store.pending_outbound() if f.kind == "completion.submitted"]
    assert len(completions) == 1
    assert store.attempt_count("ch_1", "nd_build") == 1  # no retry consumed across the whole cycle


def test_a_replayed_judge_park_resume_over_the_same_stale_elicitation_records_one_advance(tmp_path: Path):
    """A crash before the fresh elicitation launches leaves the stale one standing: the retry
    carries the same superseded identity, so it appends nothing a second time."""
    store = _store(tmp_path)
    _seed_exited_lease(store)
    limit = UsageLimit(resets_at=None, detail="You've hit your session limit")
    harness = FakeHarness(handle=_HANDLE, verdict="pass", usage_limit=limit, usage_limit_from_call=2)
    ctx = _limited_ctx(store, harness)
    Advance(ctx).run()  # launches the detached elicitation
    Advance(ctx).run()  # collects it — usage-limited, parked with the record left standing
    lease = store.active_lease("lease_1")
    assert lease is not None
    standing = store.in_flight_elicitation("lease_1", 1)
    assert standing is not None
    key = iso_utc(standing.first_launched_at)
    harness.usage_limit = None

    DormantSession(ctx, lease).resume_judge_usage_limit_park(_NOW + timedelta(minutes=1), superseded_invocation=key)
    first = store.current_start("lease_1", 1, "judge")
    DormantSession(ctx, lease).resume_judge_usage_limit_park(_NOW + timedelta(minutes=2), superseded_invocation=key)
    replayed = store.current_start("lease_1", 1, "judge")

    assert first is not None and replayed == first
    assert first.at == _NOW + timedelta(minutes=1)


def test_a_usage_limit_park_resumes_the_same_lease_in_place_once_the_floor_opens(tmp_path: Path):
    """The floor opening wakes the same session and epoch without consuming a retry."""
    store = _store(tmp_path)
    _seed_exited_lease(store)
    limit = UsageLimit(resets_at=_NOW + timedelta(hours=1), detail="limited")
    harness = FakeHarness(handle=_HANDLE, verdict="pass", usage_limit=limit)
    ctx = _limited_ctx(store, harness)

    Advance(ctx).run()
    assert store.pause_parked_lease_ids() == {"lease_1"}

    Advance(ctx).run()  # still held — re-polled, nothing changes
    assert harness.resumed == []
    assert store.pause_parked_lease_ids() == {"lease_1"}

    _clear_runner_floor(store, _NOW)
    Advance(ctx).run()

    assert harness.resumed == [
        ("/ws/e1", "sess-a", "# The operator resumed this chunk; continue your task where you left off.")
    ]
    assert store.pause_parked_lease_ids() == set()
    lease = store.active_lease("lease_1")
    assert lease is not None and lease.epoch == 1 and lease.session_id == "sess-a"
    assert store.attempt_count("ch_1", "nd_build") == 1  # still no retry consumed
    assert store.local_paused() is False


def test_a_mark_written_earlier_in_the_pass_keeps_a_later_pause_parked_lease_asleep(tmp_path: Path):
    """Every park reads the floor fresh: lease_1 wakes ahead of the limit, lease_2's exit marks it, lease_3 must stay
    parked."""
    store = _store(tmp_path)
    hub = FakeHub()
    for i in (1, 2, 3):
        store.record_mint(
            new_mint(
                NewLease(
                    lease_id=f"lease_{i}",
                    chunk_id=f"ch_{i}",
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
            f"lease_{i}",
            pid=100 + i,
            process_start_time=f"start-{100 + i}",
            session=SessionReference(CLAUDE_CODE_HARNESS_ID, f"sess-{i}"),
            spawned_at=_NOW,
        )
        store.record_binding(
            chunk_id=f"ch_{i}", environment_id=f"e{i}", workdir=f"/ws/e{i}", bound_at=_NOW, workspace_id="ws1"
        )
        hub.chunks[f"ch_{i}"] = ChunkState(
            chunk_id=f"ch_{i}",
            status=ChunkStatus.RUNNING,
            latest_epoch=1,
            route_runner_id="r1",
            route_workspace_id="ws1",
            route_environment_ids=[f"e{i}"],
        )
        hub.envelopes[f"ch_{i}"] = make_envelope(f"ch_{i}", "build", node_id="nd_build", choices=_CHOICES)
    for i in (1, 3):
        store.record_pause_park(lease_id=f"lease_{i}", chunk_id=f"ch_{i}", parked_at=_NOW)
    limit = UsageLimit(resets_at=_NOW + timedelta(hours=1), detail="limited")
    harness = FakeHarness(handle=_HANDLE, verdict="pass", usage_limit=limit)
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({f"e{i}": f"/ws/e{i}" for i in (1, 2, 3)}),
        harness=harness,
        probe=FakeProbe(),
        clock=FixedClock(_NOW),
    )

    Advance(ctx).run()

    assert store.local_paused() is False
    assert [session for _, session, _ in harness.resumed] == ["sess-1"]
    assert store.pause_parked_lease_ids() == {"lease_2", "lease_3"}  # lease_2 parked by its own usage limit


def test_a_usage_limit_over_an_operator_pause_marks_and_leaves_the_brake_as_it_stood(tmp_path: Path):
    """A usage limit never touches the brake: an operator's standing pause keeps its one fact."""
    store = _store(tmp_path)
    _seed_exited_lease(store)
    limit = UsageLimit(resets_at=_NOW, detail="limited")
    ctx = _limited_ctx(store, FakeHarness(handle=_HANDLE, verdict="pass", usage_limit=limit))
    _pause_locally(store, ctx, paused=True)  # an operator pause, already standing

    Advance(ctx).run()

    assert store.pause_parked_lease_ids() == {"lease_1"}  # still parks
    assert store.latest_usage_limit_mark() is not None
    reports = [f for f in store.pending_outbound() if f.kind == RUNNER_LOCALLY_PAUSED]
    assert len(reports) == 1  # the operator's own engagement — no second one
    assert json.loads(reports[0].payload)["by"] == "operator"


def test_a_usage_limit_park_wakes_on_its_own_once_the_reset_passes(tmp_path: Path):
    """A runner naming no subscription has no sample to wait on: its hold opens at the reset the harness named, with
    nobody acting."""
    store = _store(tmp_path)
    _seed_exited_lease(store)
    limit = UsageLimit(resets_at=_NOW + timedelta(hours=1), detail="limited")
    harness = FakeHarness(handle=_HANDLE, verdict="pass", usage_limit=limit)
    clock = FixedClock(_NOW)
    ctx = _limited_ctx(store, harness, clock=clock)
    Advance(ctx).run()
    assert store.pause_parked_lease_ids() == {"lease_1"}

    clock.advance(timedelta(minutes=59))
    Advance(ctx).run()
    assert harness.resumed == []

    clock.advance(timedelta(minutes=1))
    harness.usage_limit = None
    Advance(ctx).run()

    assert [session for _, session, _ in harness.resumed] == ["sess-a"]
    assert store.pause_parked_lease_ids() == set()
    assert store.local_paused() is False


def test_a_replayed_mark_and_park_writes_one_mark(tmp_path: Path):
    """A crash between the mark and the park re-classifies the exit and marks again: the invocation is already
    marked, so the replay writes nothing."""
    store = _store(tmp_path)
    _seed_exited_lease(store)
    limit = UsageLimit(resets_at=_NOW + timedelta(hours=1), detail="limited")
    clock = FixedClock(_NOW)
    ctx = _limited_ctx(store, FakeHarness(handle=_HANDLE, verdict="pass", usage_limit=limit), clock=clock)
    lease = store.active_lease("lease_1")
    assert lease is not None

    mark_and_park_worker(ctx, lease, limit, generation=1)
    clock.advance(timedelta(minutes=1))
    mark_and_park_worker(ctx, lease, limit, generation=1)

    mark = store.latest_usage_limit_mark()
    assert mark is not None and mark.marked_at == _NOW  # the replay, stamped later, wrote nothing


def _engage(service: PauseService) -> None:
    service.engage(by="runner-ceiling", reason="spend ceiling")


def _operator_pause(service: PauseService) -> None:
    service.set_local_pause(paused=True, by="operator")


@pytest.mark.parametrize("act", [_engage, _operator_pause])
def test_a_brake_verb_reads_and_writes_under_the_brake_lock_once(tmp_path: Path, act: Callable[[PauseService], None]):
    """Each verb that sets the brake reads it on a locked unit and writes once, on that same unit: a second call
    finds the brake engaged and writes nothing."""
    store = _store(tmp_path)
    seen: list[tuple[str, object]] = []

    class _Spy(SqlAlchemyRunnerStore):
        def local_brake(self, *, transaction: RunnerReadTransaction | None = None) -> LocalBrake:
            seen.append(("read", transaction))
            return super().local_brake(transaction=transaction)

        def record_local_pause(self, **fact: Any) -> int:
            seen.append(("write", fact["transaction"]))
            return super().record_local_pause(**fact)

    spy = _Spy(store.engine, runner_store_errors(), store.connections.runner_id)
    service = pause_service_over(spy, FixedClock(_NOW))
    act(service)
    act(service)

    assert [step for step, _ in seen] == ["read", "write", "read"]
    assert all(getattr(unit, "locked", False) for _, unit in seen)
    assert seen[0][1] is seen[1][1]
    assert len(_local_pause_reports(spy)) == 1


def test_a_reasoned_engage_over_an_operator_pause_keeps_the_operators_fact(tmp_path: Path):
    store = _store(tmp_path)
    pause_service_over(store, FixedClock(_NOW)).set_local_pause(paused=True, by="operator")

    pause_service_over(store, FixedClock(_NOW)).engage(by="runner-ceiling", reason="spend ceiling")

    assert store.local_pause_reason() is None
    assert [json.loads(f.payload)["by"] for f in _local_pause_reports(store)] == ["operator"]


def test_ceiling_pause_still_engages_and_behaves_unmodified(tmp_path: Path):
    """`PauseService.engage` carries the ceiling's own behavior unchanged — the migration
    off a direct store call changes no observable fact."""
    store = _store(tmp_path)
    _record_usage(store, cost=7.0, recorded_at=_NOW)
    ctx = make_context(
        store,
        hub=FakeHub(),
        provider=FakeProvider({}),
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=FakeProbe(),
        clock=FixedClock(_NOW),
        config=_ceiling_config(5.0),
    )

    SpendCeiling(ctx).run()

    assert store.local_paused() is True
    reports = [f for f in store.pending_outbound() if f.kind == RUNNER_LOCALLY_PAUSED]
    assert len(reports) == 1
    payload = json.loads(reports[0].payload)
    assert payload["by"] == "runner-ceiling"
    assert "5.00" in payload["reason"] and "7.00" in payload["reason"]


def _ctx_with_a_crash_left_binding(tmp_path: Path, *, route_runner_id: str | None = None):
    """A binding left by a crash between env acquire and claim, on a chunk the hub still reads READY."""
    store = _store(tmp_path)
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    hub = FakeHub()
    hub.chunks["ch_1"] = ChunkState(
        chunk_id="ch_1",
        status=ChunkStatus.READY,
        latest_epoch=1,
        route_runner_id=route_runner_id,
        environments_wanted=1,
    )
    env = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)
    hub.claim_outcome = claimed_outcome("ch_1", env)
    hub.queue = []  # nothing new to fill — only the interrupted-claim reclaim could act
    harness = FakeHarness(handle=_HANDLE, verdict=None)
    provider = FakeProvider({"e1": "/ws/e1"})
    ctx = make_context(store, hub=hub, provider=provider, harness=harness, probe=FakeProbe())
    return ctx, hub, store, harness, provider


def test_a_locally_paused_runner_does_not_reclaim_a_crash_left_binding_until_it_starts(tmp_path: Path):
    ctx, hub, store, harness, provider = _ctx_with_a_crash_left_binding(tmp_path)
    _pause_locally(store, ctx, paused=True)

    Fill(ctx).run()

    assert hub.claims == []
    assert harness.spawns == []
    assert provider.released == []
    assert store.held_environment_ids() == ["e1"]  # kept, so the reclaim can happen later

    _pause_locally(store, ctx, paused=False)
    Fill(ctx).run()

    assert len(hub.claims) == 1
    assert len(harness.spawns) == 1


def test_a_hub_paused_runner_does_not_reclaim_a_crash_left_binding(tmp_path: Path):
    ctx, hub, store, harness, _provider = _ctx_with_a_crash_left_binding(tmp_path)
    hub.paused = True
    Pull(ctx).run()  # mirror the hub's brake on

    Fill(ctx).run()

    assert hub.claims == []
    assert harness.spawns == []
    assert store.held_environment_ids() == ["e1"]


def test_a_locally_paused_runner_still_releases_a_binding_another_runner_won(tmp_path: Path):
    ctx, hub, store, harness, provider = _ctx_with_a_crash_left_binding(tmp_path)
    hub.chunks["ch_1"] = ChunkState(
        chunk_id="ch_1", status=ChunkStatus.RUNNING, latest_epoch=1, route_runner_id="r_other"
    )
    _pause_locally(store, ctx, paused=True)

    Fill(ctx).run()

    assert hub.claims == []
    assert harness.spawns == []
    assert store.held_environment_ids() == []
    assert provider.released != []


def _local_pause_reports(store: SqlAlchemyRunnerStore):
    return [f for f in store.pending_outbound() if f.kind in (RUNNER_LOCALLY_PAUSED, RUNNER_LOCALLY_RESUMED)]


def test_an_operator_pause_over_a_reasoned_brake_keeps_the_reason_and_reports_nothing(tmp_path: Path):
    """An operator's pause over a usage-limit or spend brake writes nothing: the standing reason
    survives locally and no second report reaches the hub."""
    store = _store(tmp_path)
    service = pause_service_over(store, FixedClock(_NOW))
    service.engage(by="usage-limit", reason="usage limit: claude-code")

    service.set_local_pause(paused=True, by="operator")

    assert store.local_paused() is True
    assert store.local_pause_reason() == "usage limit: claude-code"
    reports = _local_pause_reports(store)
    assert len(reports) == 1
    assert json.loads(reports[0].payload)["reason"] == "usage limit: claude-code"


def test_a_repause_and_a_start_when_released_write_nothing(tmp_path: Path):
    """Setting the brake to the state it already holds writes no fact and no report."""
    store = _store(tmp_path)
    service = pause_service_over(store, FixedClock(_NOW))

    service.set_local_pause(paused=False, by="operator")
    assert _local_pause_reports(store) == []

    service.set_local_pause(paused=True, by="operator")
    service.set_local_pause(paused=True, by="operator")
    assert [f.kind for f in _local_pause_reports(store)] == [RUNNER_LOCALLY_PAUSED]

    service.set_local_pause(paused=False, by="operator")
    service.set_local_pause(paused=False, by="operator")
    assert [f.kind for f in _local_pause_reports(store)] == [RUNNER_LOCALLY_PAUSED, RUNNER_LOCALLY_RESUMED]
    assert store.local_paused() is False
