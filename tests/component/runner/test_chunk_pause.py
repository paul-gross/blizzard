"""The runner loop honors a hub-side chunk pause — loop component tier.

A pause must keep the claim — interrupt the worker, park the lease, hold environments — and
resume the same session when it clears; a pause is not a detach. Every test drives the
full composed tick since this subsystem's bugs are step-ordering bugs.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select
from structlog.testing import capture_logs
from structlog.typing import EventDict

from tests.support.liveness_cutoffs import HUNG_AFTER
from tests.support.runner_fakes import (
    FIXTURE_RUNNER_ID,
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    SqlAlchemyRunnerStore,
    make_context,
    make_envelope,
    make_store,
    make_stores,
    serving,
    usage_limit_mark,
)
from tests.support.runner_mint import new_mint
from tests.support.takeover_unit import record_local_pause_in_unit
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.fact_kinds import (
    ESCALATION_RECORDED,
    LEASE_MINTED,
    RUNNER_LOCALLY_PAUSED,
    RUNNER_LOCALLY_RESUMED,
    USAGE_RECORDED,
)
from winter_fleet.foundation.node_steps import ApplyOutcome, SessionMode
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.foundation.usage_kind import UsageKind
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.harness.usage import UsageSample
from winter_fleet.runner.hub.client import HubQuestion
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.lifecycle.attempt import Attempt
from winter_fleet.runner.lifecycle.held_chunk import HeldChunk
from winter_fleet.runner.lifecycle.resume_intents import ResumeIntents
from winter_fleet.runner.lifecycle.spawn import Spawner
from winter_fleet.runner.loop.context import LoopConfig, LoopContext
from winter_fleet.runner.loop.steps import Advance, Fill, Pull, Reap
from winter_fleet.runner.loop.tick import tick
from winter_fleet.runner.node_steps.chunk_state import ChunkPause, ChunkState
from winter_fleet.runner.node_steps.submissions import ApplyReply
from winter_fleet.runner.store import schema as runner_schema
from winter_fleet.runner.throttle.gate import StartKind

_NOW = datetime(2026, 7, 16, 12, 0, 0, tzinfo=UTC)
_HANDLE = WorkerHandle(session_id="sess-a", pid=100, process_start_time="start-100", pgid=100)
_CHOICES = [("pass", "meets criteria"), ("fail", "does not")]


def _store(tmp_path: Path):
    return make_store(f"sqlite:///{tmp_path / 'runner.db'}")


def _seed_running_lease(
    store: SqlAlchemyRunnerStore,
    *,
    chunk: str = "ch_1",
    lease: str = "lease_1",
    pid: int = 100,
    start: str = "start-100",
) -> None:
    """A build lease spawned into env e1, plus its binding. The probe decides liveness."""
    store.record_mint(
        new_mint(
            NewLease(
                lease_id=lease,
                chunk_id=chunk,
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
        lease,
        pid=pid,
        process_start_time=start,
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
        pgid=pid,
    )
    store.record_binding(chunk_id=chunk, environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")


class _ExitingProbe(FakeProbe):
    """A worker that exits on its SIGINT, the way a real harness does — the
    pause's interrupt is what ends it, never a kill."""

    def interrupt_group(self, pgid: int) -> None:
        super().interrupt_group(pgid)
        self.alive = {(p, st) for (p, st) in self.alive if p != pgid}
        self.groups_alive.discard(pgid)


def _paused_chunk(
    chunk: str = "ch_1", *, runner_id: str = "r1", status: ChunkStatus = ChunkStatus.PAUSED
) -> ChunkState:
    """A chunk the operator paused, still routed to us. ``status`` is overridable: the
    runner must key on the pause fact, not the derived status, since a paused+asked chunk
    derives ``waiting_on_human`` while still carrying ``pause``.
    """
    return ChunkState(
        chunk_id=chunk,
        status=status,
        latest_epoch=1,
        route_runner_id=runner_id,
        route_workspace_id="ws1",
        route_environment_ids=["e1"],
        pause=ChunkPause(by="operator", set_at="2026-07-16T12:00:00Z"),
    )


def _running_chunk(chunk: str = "ch_1", *, runner_id: str = "r1") -> ChunkState:
    """The same chunk unpaused — no ``pause`` view."""
    return ChunkState(
        chunk_id=chunk,
        status=ChunkStatus.RUNNING,
        latest_epoch=1,
        route_runner_id=runner_id,
        route_workspace_id="ws1",
        route_environment_ids=["e1"],
    )


def _closure_reasons(store: SqlAlchemyRunnerStore, lease_id: str = "lease_1") -> list[str]:
    return [c.reason for c in store.list_closed_leases(10) if c.lease.lease_id == lease_id]


def _make_ctx(
    store: SqlAlchemyRunnerStore,
    hub: FakeHub,
    harness: FakeHarness,
    probe: FakeProbe,
    *,
    clock: FixedClock | None = None,
    config: LoopConfig | None = None,
) -> LoopContext:
    return make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=harness,
        probe=probe,
        clock=clock,
        config=config,
    )


def _pause_locally(store: SqlAlchemyRunnerStore, ctx: LoopContext, *, paused: bool) -> None:
    """Set the runner's own brake, the way `PATCH /runner` does — fact + report, one write.

    The twin of `tests/support/paused.py`'s helper, kept local rather than imported across
    test modules.
    """
    record_local_pause_in_unit(
        store,
        paused=paused,
        at=ctx.clock.now(),
        by="operator",
        report_kind=RUNNER_LOCALLY_PAUSED if paused else RUNNER_LOCALLY_RESUMED,
        report_payload=json.dumps({"by": "operator"}),
    )


# --------------------------------------------------------------------------- #
# Row 11 — THE KEYSTONE: a restart into a standing pause keeps the claim.


def test_restart_into_a_standing_pause_keeps_the_claim(tmp_path: Path):
    """A runner restarted while one of its chunks is paused must park it, not abandon it
    (plan §0.2 B) — a status-keyed RESUME branch would drop a still-routed chunk through
    to ``Attempt.abandon`` instead."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    probe = FakeProbe()  # the worker died with the daemon — a real restart's shape
    # Startup crash-recovery marks the killed-mid-work lease (the ungraceful path, #13).
    assert (
        ResumeIntents(make_stores(store)).mark_crashed(
            liveness=store, process=probe, now=_NOW + timedelta(seconds=1), stale_after=HUNG_AFTER
        )
        == 1
    )

    hub = FakeHub()
    hub.chunks["ch_1"] = _paused_chunk()  # paused while the runner was down; route still ours
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    provider = FakeProvider({"e1": "/ws/e1"})
    ctx = make_context(
        store,
        hub=hub,
        provider=provider,
        harness=harness,
        probe=probe,
        clock=FixedClock(_NOW + timedelta(seconds=1)),
    )

    tick(ctx)

    # The claim survives: the lease is still active, still ours, still session-bearing.
    lease = store.active_lease("lease_1")
    assert lease is not None, "the paused lease was closed — pause degraded into detach"
    assert lease.session_id == "sess-a" and lease.epoch == 1
    # No closure of any kind, and emphatically not `released` (the abandon's signature).
    assert _closure_reasons(store) == []
    # The environments are HELD — the whole point of keeping the claim (plan §3.1).
    assert store.held_environment_ids() == ["e1"]
    assert provider.released == []
    # It is parked on the pause, so REAP's clock is stopped and ADVANCE routes it here.
    assert store.pause_parked_lease_ids() == {"lease_1"}
    # No retry consumed, no epoch bump, no fresh lease minted.
    assert store.attempt_count("ch_1", "nd_build") == 1
    assert store.latest_epoch("ch_1") == 1
    # Nothing was resumed or spawned: the chunk is paused.
    assert harness.resumed == [] and harness.spawns == [] and harness.judged == []


def test_a_chunk_detached_and_then_paused_is_still_abandoned(tmp_path: Path):
    """Detach wins over pause — the ``ours`` conjunct on both pause branches. A chunk
    detached and paused is not ours to hold: the route is gone, so it is abandoned, not
    parked."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    probe = FakeProbe()
    assert (
        ResumeIntents(make_stores(store)).mark_crashed(
            liveness=store, process=probe, now=_NOW + timedelta(seconds=1), stale_after=HUNG_AFTER
        )
        == 1
    )

    hub = FakeHub()
    hub.chunks["ch_1"] = replace(_paused_chunk(), route_runner_id=None)  # detached at the hub, and paused too
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    provider = FakeProvider({"e1": "/ws/e1"})
    ctx = make_context(
        store,
        hub=hub,
        provider=provider,
        harness=harness,
        probe=probe,
        clock=FixedClock(_NOW + timedelta(seconds=1)),
    )

    tick(ctx)

    assert store.active_lease("lease_1") is None  # closed
    assert _closure_reasons(store) == ["released"]  # abandoned, not parked
    assert store.pause_parked_lease_ids() == set()  # emphatically NOT parked on the pause
    assert provider.released == ["e1"]  # the environments go back to the pool
    assert store.held_environment_ids() == []


# --------------------------------------------------------------------------- #
# Row 9 — PULL kills and parks, and gives up nothing else.


def test_pull_interrupts_the_worker_and_parks_the_lease_keeping_everything_else(tmp_path: Path):
    """A pause discovered on a live tick interrupts the worker and parks on that same tick —
    the inverse of an abandon, and never a SIGKILL. Each omission (release,
    closure, epoch bump, requeue) is asserted separately (plan §3.1)."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    probe = FakeProbe(alive={(100, "start-100")}, groups_alive={100})  # a LIVE worker — the pause signals it
    hub = FakeHub()
    hub.chunks["ch_1"] = _paused_chunk()
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    provider = FakeProvider({"e1": "/ws/e1"})
    ctx = make_context(store, hub=hub, provider=provider, harness=harness, probe=probe)

    tick(ctx)

    assert probe.interrupted_groups == [100]  # the worker is asked to stop — that is what a pause means
    assert probe.killed == [] and probe.killed_groups == []
    assert store.pause_parked_lease_ids() == {"lease_1"}
    # Everything else survives: claim, route, epoch, session, environments, retry budget.
    lease = store.active_lease("lease_1")
    assert lease is not None and lease.epoch == 1 and lease.session_id == "sess-a"
    assert _closure_reasons(store) == []
    assert store.held_environment_ids() == ["e1"]
    assert provider.released == []
    assert store.latest_epoch("ch_1") == 1
    assert store.attempt_count("ch_1", "nd_build") == 1
    assert harness.spawns == [] and harness.judged == []


def test_pull_parks_a_standing_pause_only_once_across_many_ticks(tmp_path: Path):
    """The park is idempotent: a standing pause does not append a park row every tick —
    the loop-level twin of the store-level ``runner:one-open-pause-park-per-lease`` fence."""
    db_url = f"sqlite:///{tmp_path / 'runner.db'}"
    store = make_store(db_url)
    _seed_running_lease(store)
    probe = _ExitingProbe(alive={(100, "start-100")}, groups_alive={100})
    hub = FakeHub()
    hub.chunks["ch_1"] = _paused_chunk()
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)
    ctx = _make_ctx(store, hub, FakeHarness(handle=_HANDLE, verdict="pass"), probe)

    for _ in range(3):
        tick(ctx)

    assert store.pause_parked_lease_ids() == {"lease_1"}
    # The kill happened once, on the tick that discovered the pause; the later ticks saw an
    # already-parked lease and did nothing at all.
    assert probe.interrupted_groups == [100]
    # Counted over the real rows, because the accessor above is a set: it cannot see a
    # duplicate, which is exactly what an unguarded park would produce.
    engine = create_engine_from_url(db_url)
    try:
        with engine.connect() as conn:
            parks = runner_schema.pause_parks
            rows = conn.execute(select(parks.c.chunk_id).where(parks.c.runner_id == FIXTURE_RUNNER_ID)).all()
    finally:
        engine.dispose()
    assert rows == [("ch_1",)], f"a standing pause appended {len(rows)} park rows — the idempotency guard is gone"


# --------------------------------------------------------------------------- #
# Row 10 — REAP never reaps a pause-park, however long it stands.


def test_reap_never_reaps_a_pause_parked_lease_however_long_it_stands(tmp_path: Path):
    """A chunk may sit paused for hours and REAP leaves it be: the stall clock is stopped, and
    ADVANCE's pause-park routing keeps the dead pid from being read as a done declaration
    (D-055)."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    probe = _ExitingProbe(alive={(100, "start-100")}, groups_alive={100})
    hub = FakeHub()
    hub.chunks["ch_1"] = _paused_chunk()
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    clock = FixedClock(_NOW)
    ctx = _make_ctx(store, hub, harness, probe, clock=clock)

    tick(ctx)  # discovers the pause: kills + parks
    assert store.pause_parked_lease_ids() == {"lease_1"}

    # Tick well past the staleness threshold, then keep going: the lease's last heartbeat
    # recedes further with every tick, which is exactly what REAP's stall signal keys on.
    clock.advance(HUNG_AFTER + timedelta(minutes=1))
    tick(ctx)
    for _ in range(2):
        clock.advance(timedelta(hours=1))
        tick(ctx)

    assert store.active_lease("lease_1") is not None  # never reaped
    assert _closure_reasons(store) == []  # no `reaped` closure, no escalation, no failure
    assert store.attempt_count("ch_1", "nd_build") == 1  # no retry consumed
    assert [f for f in store.pending_outbound() if f.kind == ESCALATION_RECORDED] == []
    assert harness.judged == []  # the killed worker was never mistaken for a finished one
    assert store.held_environment_ids() == ["e1"]
    assert store.pause_parked_lease_ids() == {"lease_1"}  # still parked, still waiting


# --------------------------------------------------------------------------- #
# Row 12 — a pause landing between two ticks: marked, unreconciled.


def test_a_pause_landing_between_two_ticks_is_reconciled_on_the_next_one(tmp_path: Path):
    """The operator pauses while the runner is up and mid-flight: the first tick leaves an
    unpaused, live chunk alone; the pause lands between ticks; the second tick discovers
    it on PULL's sweep."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    probe = _ExitingProbe(alive={(100, "start-100")}, groups_alive={100})
    hub = FakeHub()
    hub.chunks["ch_1"] = _running_chunk()  # not paused yet
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = _make_ctx(store, hub, harness, probe)

    tick(ctx)

    # Untouched: a live worker on an unpaused chunk is simply left running.
    assert probe.interrupted_groups == [] and store.pause_parked_lease_ids() == set()
    assert store.active_lease("lease_1") is not None

    hub.chunks["ch_1"] = _paused_chunk()  # the operator pauses it between the two ticks
    tick(ctx)

    assert probe.interrupted_groups == [100]
    assert store.pause_parked_lease_ids() == {"lease_1"}
    assert _closure_reasons(store) == []
    assert store.held_environment_ids() == ["e1"]


# --------------------------------------------------------------------------- #
# Row 13 — resume-in-place: same lease/epoch/session, new pid, no retry.


def test_resuming_the_chunk_restarts_the_same_session_under_the_same_lease(tmp_path: Path):
    """Unpausing resumes the same session — the point of keeping the claim (D-082): same
    lease, epoch, and session, only the pid rewritten."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    probe = _ExitingProbe(alive={(100, "start-100")}, groups_alive={100})
    hub = FakeHub()
    hub.chunks["ch_1"] = _paused_chunk()
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = _make_ctx(store, hub, harness, probe)

    tick(ctx)
    assert store.pause_parked_lease_ids() == {"lease_1"}

    # Still paused: a tick against a standing pause resumes nothing.
    tick(ctx)
    assert harness.resumed == []

    hub.chunks["ch_1"] = _running_chunk()  # the operator resumes it
    tick(ctx)

    assert harness.resumed == [
        ("/ws/e1", "sess-a", "# The operator resumed this chunk; continue your task where you left off.")
    ]
    assert store.pause_parked_lease_ids() == set()  # the park is closed
    lease = store.active_lease("lease_1")
    assert lease is not None
    assert (lease.lease_id, lease.epoch, lease.session_id) == ("lease_1", 1, "sess-a")
    assert lease.pid == 4321  # only the pid was rewritten
    assert store.attempt_count("ch_1", "nd_build") == 1  # no retry consumed
    assert store.latest_epoch("ch_1") == 1
    assert _closure_reasons(store) == []


def test_a_lifted_chunk_pause_waits_while_the_runners_floor_holds_then_resumes_once_it_opens(tmp_path: Path):
    """The unpause wake is a continuation: a standing floor keeps the park asleep, and the first tick it opens
    wakes the same session with nobody acting."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    probe = _ExitingProbe(alive={(100, "start-100")}, groups_alive={100})
    hub = FakeHub()
    hub.chunks["ch_1"] = _paused_chunk()
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    clock = FixedClock(_NOW)
    ctx = _make_ctx(store, hub, harness, probe, clock=clock)

    tick(ctx)
    assert store.pause_parked_lease_ids() == {"lease_1"}

    ctx.stores.usage_limits.record_usage_limit_mark(usage_limit_mark(_NOW, resets_in=timedelta(hours=1)))
    hub.chunks["ch_1"] = _running_chunk()  # the operator resumes it, but the floor holds
    tick(ctx)
    assert harness.resumed == []
    assert store.pause_parked_lease_ids() == {"lease_1"}

    clock.advance(timedelta(hours=1))  # the runner names no subscription: its hold opens at the reset
    tick(ctx)

    assert harness.resumed == [
        ("/ws/e1", "sess-a", "# The operator resumed this chunk; continue your task where you left off.")
    ]
    assert store.pause_parked_lease_ids() == set()


# --------------------------------------------------------------------------- #
# Row 15 — the overlap: an answer does not un-pause a chunk.


def test_an_ask_parked_and_paused_lease_does_not_resume_on_the_answer(tmp_path: Path):
    """Pause dominates the ask: answering a paused chunk's question does not restart it.
    While paused, the answer sits unclaimed; when the pause lifts, the answer — not the
    unpause — resumes the session, on the following tick."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    probe = FakeProbe()  # the asking worker exited (ask-and-exit)
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="q_1", parked_at=_NOW)
    hub = FakeHub()
    # Paused AND ask-parked: the status hides the pause, the `pause` field is the only witness.
    hub.chunks["ch_1"] = _paused_chunk(status=ChunkStatus.WAITING_ON_HUMAN)
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)
    hub.questions["q_1"] = HubQuestion(
        question_id="q_1",
        chunk_id="ch_1",
        runner_id="r1",
        epoch=1,
        question="which way?",
        options=[],
        asked_at="2026-07-16T12:00:00Z",
        answered=True,
        answer="go left",
        answered_by="operator",
    )
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = _make_ctx(store, hub, harness, probe)

    tick(ctx)

    # The answer is sitting right there, and the chunk stays dormant: it is paused.
    assert harness.resumed == []
    assert store.pause_parked_lease_ids() == {"lease_1"}
    assert store.ask_parked_lease_ids() == {"lease_1"}  # the ask-park survives underneath
    assert _closure_reasons(store) == []

    hub.chunks["ch_1"] = _running_chunk()  # the operator resumes the chunk
    tick(ctx)

    # The unpause clears the pause-park but does NOT itself resume: the chunk is still dormant
    # on its question, and an answer is what restarts it.
    assert harness.resumed == []
    assert store.pause_parked_lease_ids() == set()
    assert store.ask_parked_lease_ids() == {"lease_1"}

    tick(ctx)

    # Now the ordinary answer-resume delivers it — with the answer, not the pause message.
    assert harness.resumed == [("/ws/e1", "sess-a", "# Answer from operator. Continue.\ngo left")]
    assert store.ask_parked_lease_ids() == set()
    assert store.attempt_count("ch_1", "nd_build") == 1


def test_a_suppressed_pause_resume_writes_no_fact_even_on_the_ask_park_path(tmp_path: Path):
    """The local brake gates ``_resume_if_unpaused`` above its fact writes, not merely
    above its spawn: the ask-park's early return writes a fact before reaching the spawn,
    so a lower gate would clear the pause-park while declining to work."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    probe = FakeProbe()  # the asking worker exited (ask-and-exit)
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="q_1", parked_at=_NOW)
    hub = FakeHub()
    hub.paused = False  # the hub's *runner* brake (D-043) is off — not the lever under test
    hub.chunks["ch_1"] = _paused_chunk(status=ChunkStatus.WAITING_ON_HUMAN)  # paused AND asked
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)
    hub.questions["q_1"] = HubQuestion(
        question_id="q_1",
        chunk_id="ch_1",
        runner_id="r1",
        epoch=1,
        question="which way?",
        options=[],
        asked_at="2026-07-16T12:00:00Z",
        answered=True,
        answer="go left",
        answered_by="operator",
    )
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = _make_ctx(store, hub, harness, probe)
    _pause_locally(store, ctx, paused=True)

    tick(ctx)  # PULL parks the pause regardless of the local brake — a kill is not a spawn
    assert store.pause_parked_lease_ids() == {"lease_1"}
    assert store.ask_parked_lease_ids() == {"lease_1"}

    hub.chunks["ch_1"] = _running_chunk()  # the operator resumes the CHUNK; the brake stays on
    tick(ctx)

    # The gate fired first, so the step wrote nothing: a gate sitting any lower would have
    # taken the ask-park early return and cleared this park instead.
    assert store.pause_parked_lease_ids() == {"lease_1"}, (
        "a locally-paused runner cleared a pause-park — the brake gate sits below a fact write"
    )
    assert store.ask_parked_lease_ids() == {"lease_1"}
    assert harness.resumed == []

    _pause_locally(store, ctx, paused=False)  # the brake clears
    tick(ctx)

    # Only now does the pause-park clear — and the unpause still does not itself resume: the
    # answer does, on the following tick (pause dominates the ask, as ever).
    assert store.pause_parked_lease_ids() == set()
    assert harness.resumed == []

    tick(ctx)

    assert harness.resumed == [("/ws/e1", "sess-a", "# Answer from operator. Continue.\ngo left")]
    assert store.attempt_count("ch_1", "nd_build") == 1
    # The resume re-supplied the per-lease identity a resumed worker needs (`--resume`
    # inherits none of the spawn env) and re-minted the capability token.
    preamble, chunk_id = harness.resumed_identity[-1]
    assert preamble is not None and preamble.lease_id == "lease_1" and preamble.lease_token
    assert chunk_id == "ch_1"
    assert store.lease_token_hash("lease_1") is not None  # re-minted on resume


# --------------------------------------------------------------------------- #
# Row 16 — seams 11/16 both rest on the lease staying ACTIVE. Tested separately.


def test_fill_does_not_reconcile_a_pause_parked_chunk_as_an_interrupted_claim(tmp_path: Path):
    """FILL's ``_reconcile_interrupted_claims`` skips a pause-parked chunk (seam 11): the
    active lease ``_kill_and_park_paused`` leaves behind is what keeps FILL from spawning
    a worker into it while paused."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    probe = _ExitingProbe(alive={(100, "start-100")}, groups_alive={100})
    hub = FakeHub()
    hub.chunks["ch_1"] = _paused_chunk()
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = _make_ctx(store, hub, harness, probe)

    tick(ctx)  # kills + parks
    Fill(ctx).run()  # the seam under test, driven again on the parked shape

    # The load-bearing fact: the lease is still ACTIVE, so the reconciler skips the chunk.
    assert store.active_lease_for_chunk("ch_1") is not None
    assert harness.spawns == []  # nothing adopted, nothing re-spawned into the paused chunk
    assert hub.claims == []
    assert store.latest_epoch("ch_1") == 1  # no epoch bumped out from under the pause


def test_advance_does_not_drive_a_pause_parked_chunk_as_a_held_chunk(tmp_path: Path):
    """ADVANCE's ``_advance_held_chunk`` skips a pause-parked chunk (seam 16): its active
    lease keeps it unrouted, and its killed worker is never read as a done declaration
    (D-055)."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    probe = _ExitingProbe(alive={(100, "start-100")}, groups_alive={100})
    hub = FakeHub()
    hub.chunks["ch_1"] = _paused_chunk()
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = _make_ctx(store, hub, harness, probe)

    tick(ctx)  # kills + parks
    Advance(ctx).run()  # the seam under test, driven again on the parked shape

    assert store.active_lease_for_chunk("ch_1") is not None
    # No verdict elicited from the killed worker, and nothing buffered on its behalf.
    assert harness.judged == []
    assert [f for f in store.pending_outbound() if f.kind == "completion.submitted"] == []
    assert hub.completions == []
    assert store.attempt_count("ch_1", "nd_build") == 1


# --------------------------------------------------------------------------- #
# Row 17 — pausing a chunk this runner never held.


def test_pausing_an_unheld_ready_chunk_simply_keeps_it_out_of_the_queue(tmp_path: Path):
    """A paused chunk nobody holds is a pure hub-side affair: given an empty queue, the
    runner produces no park, no claim, and no error path. The hub-side half is pinned in
    ``tests/component/hub/api/test_queue_shaping.py``."""
    store = _store(tmp_path)
    hub = FakeHub()
    hub.queue = []  # the hub filtered the paused chunk out of the ready queue
    hub.chunks["ch_1"] = _paused_chunk()
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = _make_ctx(store, hub, harness, FakeProbe())

    tick(ctx)

    assert hub.claims == []
    assert harness.spawns == []
    assert store.pause_parked_lease_ids() == set()  # nothing to park — no lease was ever held
    assert store.list_active_leases() == []
    assert store.held_environment_ids() == []


# --------------------------------------------------------------------------- #
# The interrupt-then-kill park: envelope recorded, survivor killed only past the budget, no waits.


def _usage_payloads(store: SqlAlchemyRunnerStore):
    return [json.loads(b.payload) for b in store.pending_outbound() if b.kind == USAGE_RECORDED]


def _sample(kind: UsageKind, *, cost_usd: float | None) -> UsageSample:
    return UsageSample(
        kind=kind,
        model="fake-model",
        input_tokens=7,
        output_tokens=3,
        cache_read_tokens=0,
        cache_create_tokens=0,
        cost_usd=cost_usd,
    )


class _EnvelopeWritingProbe(_ExitingProbe):
    """A worker that answers its SIGINT the way Claude Code does: it writes its result
    envelope to its generation's stdout file, then exits."""

    def __init__(
        self,
        stdout_path: Path,
        *,
        alive: set[tuple[int, str | None]] | None = None,
        groups_alive: set[int] | None = None,
    ) -> None:
        super().__init__(alive=alive, groups_alive=groups_alive)
        self._stdout_path = stdout_path

    def interrupt_group(self, pgid: int) -> None:
        self._stdout_path.write_text('{"type": "result", "subtype": "error_during_execution", "is_error": true}')
        super().interrupt_group(pgid)


def test_a_worker_that_exits_on_its_interrupt_has_its_generation_recorded_after_the_resume(tmp_path: Path):
    """AC1/AC3: the park is durable on the tick that interrupts, the worker is never
    SIGKILLed, and once the operator resumes, the paused generation's tokens and billed cost
    are recorded off the envelope its SIGINT let it write."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    stdout_dir = tmp_path / "stdout"
    stdout_dir.mkdir()
    probe = _EnvelopeWritingProbe(stdout_dir / "lease_1.1.stdout", alive={(100, "start-100")}, groups_alive={100})
    hub = FakeHub()
    hub.chunks["ch_1"] = _paused_chunk()
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)
    harness = FakeHarness(handle=_HANDLE, verdict="pass", usage_by_kind={"spawn": _sample("spawn", cost_usd=0.42)})
    config = LoopConfig(
        runner_name="r1",
        runner_id=FIXTURE_RUNNER_ID,
        bindings=serving(),
        agents=1,
        worker_stdout_dir=str(stdout_dir),
    )
    ctx = _make_ctx(store, hub, harness, probe, config=config)

    tick(ctx)

    assert probe.interrupted_groups == [100] and probe.killed_groups == [] and probe.killed == []
    assert store.pause_parked_lease_ids() == {"lease_1"}  # parked on the interrupting tick itself

    hub.chunks["ch_1"] = _running_chunk()
    tick(ctx)

    assert len(harness.resumed) == 1
    spawn_payloads = [p for p in _usage_payloads(store) if p["kind"] == "spawn"]
    assert len(spawn_payloads) == 1
    assert spawn_payloads[0]["input_tokens"] == 7
    assert spawn_payloads[0]["cost_usd"] == 0.42


def test_a_worker_that_ignores_its_interrupt_is_killed_only_once_the_drain_budget_passes(tmp_path: Path):
    """Before ``parked_at`` plus the configured drain the survivor is neither killed nor woken, pause lifted or not;
    the first tick at it SIGKILLs, and the session wakes only once nothing of the lease's is alive."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    probe = FakeProbe(alive={(100, "start-100")}, groups_alive={100})  # ignores SIGINT: stays alive
    clock = FixedClock(_NOW)
    hub = FakeHub()
    hub.chunks["ch_1"] = _paused_chunk()
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = _make_ctx(store, hub, harness, probe, clock=clock)
    ctx = replace(ctx, config=replace(ctx.config, shutdown_drain_seconds=5.0))

    tick(ctx)
    assert probe.interrupted_groups == [100] and probe.killed_groups == []
    assert store.open_pause_parks()["lease_1"].parked_at == _NOW

    hub.chunks["ch_1"] = _running_chunk()  # the operator resumes it right away
    clock.advance(timedelta(seconds=4))
    tick(ctx)

    assert probe.killed_groups == [] and probe.killed == []  # within the budget: left alone
    assert harness.resumed == []  # and not woken beside its live predecessor
    assert store.pause_parked_lease_ids() == {"lease_1"}

    clock.advance(timedelta(seconds=1))
    tick(ctx)

    assert probe.killed_groups == [100]  # the first tick at the deadline kills the survivor
    assert harness.resumed == []  # the leader still reads alive this tick — no wake beside it

    probe.alive = set()  # the SIGKILL has taken
    tick(ctx)

    assert len(harness.resumed) == 1
    assert store.pause_parked_lease_ids() == set()
    lease = store.active_lease("lease_1")
    assert lease is not None and (lease.epoch, lease.session_id, lease.pid) == (1, "sess-a", 4321)


def test_an_in_flight_elicitation_is_interrupted_and_its_judge_usage_booked_before_the_resume(tmp_path: Path):
    """The park names the elicitation it interrupted; once that process has exited, the
    teardown books its ``judge`` usage against the paused generation and clears the
    record — ahead of the pause-lifted gate — and resume then wakes the worker."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    probe = _ExitingProbe()  # the worker has already exited on its own; the judge is what's live
    hub = FakeHub()
    hub.chunks["ch_1"] = _running_chunk()
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)
    harness = FakeHarness(handle=_HANDLE, verdict="pass", usage_by_kind={"judge": _sample("judge", cost_usd=0.05)})
    ctx = _make_ctx(store, hub, harness, probe)

    tick(ctx)  # ADVANCE launches the verdict elicitation
    elicitation = store.in_flight_elicitation("lease_1", 1)
    assert elicitation is not None and elicitation.pid == 8888
    probe.alive, probe.groups_alive = {(8888, "judge-start")}, {8888}

    hub.chunks["ch_1"] = _paused_chunk()
    tick(ctx)

    assert probe.interrupted_groups == [8888] and probe.killed_groups == []
    assert store.open_pause_parks()["lease_1"].interrupted_elicitation_id == elicitation.id
    # The elicitation exited on its SIGINT within this same tick, so the teardown already
    # booked and cleared it — before the still-standing pause was ever consulted.
    assert store.in_flight_elicitation("lease_1", 1) is None
    judge_payloads = [p for p in _usage_payloads(store) if p["kind"] == "judge"]
    assert len(judge_payloads) == 1
    assert judge_payloads[0]["cost_usd"] == 0.05
    assert harness.resumed == []  # still paused

    hub.chunks["ch_1"] = _running_chunk()
    tick(ctx)

    assert len(harness.resumed) == 1
    assert store.pause_parked_lease_ids() == set()


def test_a_usage_limit_judge_parks_standing_record_is_left_untouched_by_the_teardown(tmp_path: Path):
    """AC5: a park that named no elicitation owns none — the usage-limit judge park's
    deliberately standing record is neither signalled nor cleared while it stands."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    probe = FakeProbe()
    hub = FakeHub()
    hub.chunks["ch_1"] = _running_chunk()
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = _make_ctx(store, hub, harness, probe)

    tick(ctx)  # ADVANCE launches the verdict elicitation
    elicitation = store.in_flight_elicitation("lease_1", 1)
    assert elicitation is not None
    lease = store.active_lease("lease_1")
    assert lease is not None
    Attempt(ctx, lease).park_usage_limited()  # the judge's own usage-limit park: record left standing
    assert store.open_pause_parks()["lease_1"].interrupted_elicitation_id is None

    hub.chunks["ch_1"] = _paused_chunk()
    tick(ctx)
    tick(ctx)

    assert probe.interrupted_groups == [] and probe.killed_groups == []
    assert store.in_flight_elicitation("lease_1", 1) == elicitation
    assert _usage_payloads(store) == []


@pytest.mark.parametrize(("session", "resume_from"), [(None, None), (SessionMode.RESUME, "sess-a")])
def test_a_next_node_under_a_chunk_pause_holds_the_binding_and_enters_once_unpaused(
    tmp_path: Path, session: SessionMode | None, resume_from: str | None
) -> None:
    """A paused chunk starts no worker on the apply arm: the binding is held, and FILL's adopt of
    the running chunk at the runner's own epoch enters the node once the pause lifts — through the
    node's declared session, so a resuming node continues the chunk's session."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    store.record_closure(lease_id="lease_1", chunk_id="ch_1", node_id="nd_build", reason="transitioned", closed_at=_NOW)
    hub = FakeHub()
    hub.chunks["ch_1"] = _paused_chunk()
    next_env = make_envelope("ch_1", "review", node_id="nd_review", choices=_CHOICES, session=session)
    hub.envelopes["ch_1"] = next_env
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = _make_ctx(store, hub, harness, FakeProbe())

    HeldChunk(ctx, "ch_1").apply(ApplyOutcome.NEXT, next_env, store.bindings_for_chunk("ch_1"))

    assert harness.spawns == []
    assert store.held_environment_ids() == ["e1"]

    hub.chunks["ch_1"] = _running_chunk()
    Fill(_make_ctx(store, hub, harness, FakeProbe())).run()

    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.node_name == "review"
    assert harness.resume_froms == [resume_from]


# --------------------------------------------------------------------------- #
# The spawn gate reads the chunk's own pause: a paused chunk starts no worker by any path.


def _seed_orphan_lease(store: SqlAlchemyRunnerStore, *, retries_max: int = 2) -> None:
    """A lease minted but never spawned (no pid/session) — REAP's orphan case."""
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_1",
                chunk_id="ch_1",
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
                epoch=1,
                retries_max=retries_max,
                created_at=_NOW,
            )
        )
    )
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")


def _suppressed_chunk_paused(logs: list[EventDict], *, via: str) -> list[EventDict]:
    return [
        entry
        for entry in logs
        if entry["event"] == "spawn suppressed — chunk paused" and entry["via"] == via and entry["chunk_id"] == "ch_1"
    ]


def test_an_orphan_already_paused_at_recovery_is_held(tmp_path: Path):
    store = _store(tmp_path)
    _seed_orphan_lease(store)
    hub = FakeHub()
    hub.chunks["ch_1"] = replace(_paused_chunk(), route_id="route_1")
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = _make_ctx(store, hub, harness, FakeProbe())

    Reap(ctx).run()

    assert store.active_lease("lease_1") is not None
    assert store.held_environment_ids() == ["e1"]


def test_a_reaped_orphan_on_a_paused_chunk_is_not_respawned_until_the_chunk_resumes(tmp_path: Path):
    store = _store(tmp_path)
    _seed_orphan_lease(store)

    class PausingHub(FakeHub):
        def chunk_statuses(self, chunk_ids: Iterable[str]) -> dict[str, ChunkState]:
            result = super().chunk_statuses(chunk_ids)
            if len(self.chunk_statuses_calls) == 1:
                self.chunks["ch_1"] = _paused_chunk()
            return result

    hub = PausingHub()
    # Pause after recovery checks the route but before the requeue checks its spawn gate.
    hub.chunks["ch_1"] = replace(_running_chunk(), route_id="route_1")
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)
    harness = FakeHarness(
        handle=WorkerHandle(session_id="sess-b", pid=202, process_start_time="start-202", pgid=202), verdict="pass"
    )
    ctx = _make_ctx(store, hub, harness, FakeProbe())

    with capture_logs() as logs:
        Reap(ctx).run()

    assert store.active_lease_for_chunk("ch_1") is None
    assert [(f.kind, f.lease_id) for f in store.pending_outbound() if f.kind == LEASE_MINTED] == [
        (LEASE_MINTED, "lease_1")
    ]
    assert store.held_environment_ids() == ["e1"]
    assert _suppressed_chunk_paused(logs, via="requeue")

    hub.chunks["ch_1"] = replace(_running_chunk(), route_id="route_1")
    ctx.chunk_views.invalidate("ch_1")
    Fill(ctx).run()

    lease = store.active_lease_for_chunk("ch_1")
    assert lease is not None and lease.pid == 202


def test_a_rejected_completion_on_a_paused_chunk_requeues_without_a_respawn(tmp_path: Path):
    store = _store(tmp_path)
    _seed_running_lease(store)
    hub = FakeHub()
    hub.chunks["ch_1"] = _running_chunk()
    hub.envelopes["ch_1"] = make_envelope("ch_1", "build", node_id="nd_build", choices=_CHOICES)
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.FAILURE, detail="stale epoch — fenced")]
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = _make_ctx(store, hub, harness, FakeProbe())

    Advance(ctx).run()  # launches the detached elicitation
    Advance(ctx).run()  # collects it — completion buffered
    assert [f for f in store.pending_outbound() if f.kind == "completion.submitted"]

    hub.chunks["ch_1"] = _paused_chunk()
    ctx.chunk_views.invalidate("ch_1")
    with capture_logs() as logs:
        Pull(ctx).run()  # flushes; the hub rejects; the retry arm reaches the gate

    assert store.active_lease_for_chunk("ch_1") is None
    assert [f for f in store.pending_outbound() if f.kind == LEASE_MINTED] == []
    assert _suppressed_chunk_paused(logs, via="requeue")


def test_an_unreadable_chunk_view_does_not_suppress_a_spawn(tmp_path: Path):
    store = _store(tmp_path)
    hub = FakeHub()
    hub.chunks["ch_1"] = _paused_chunk()
    hub.down = True
    ctx = _make_ctx(store, hub, FakeHarness(handle=_HANDLE, verdict="pass"), FakeProbe())

    assert Spawner(ctx).suppressed(start=StartKind.STEP, via="requeue", chunk_id="ch_1") is False
