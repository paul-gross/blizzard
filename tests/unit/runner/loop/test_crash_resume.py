"""Runner crash-resume — the ungraceful-restart re-attach (unit tier).

:func:`mark_crash_resume_intents` marks an in-flight lease for same-lease resume iff its
worker's process is gone, its current spawn recorded no session-end, and its heartbeat
was not stale when the daemon died (``bzh:steppable-loop``).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tests.support.liveness_cutoffs import HUNG_AFTER
from tests.support.runner_fakes import (
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    SqlAlchemyRunnerStore,
    make_context,
    make_store,
    make_stores,
)
from tests.support.runner_mint import new_mint
from tests.support.runner_resume_world import running_chunk
from tests.support.takeover_unit import record_ask_in_unit
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.lifecycle.resume_intents import ResumeIntents
from winter_fleet.runner.loop.steps import Resume
from winter_fleet.runner.loop.tick import tick

_NOW = datetime(2026, 7, 13, 12, 0, 0, tzinfo=UTC)
_STALE_LATER = _NOW + timedelta(hours=2)  # past HUNG_AFTER (~1h)
_HANDLE = WorkerHandle(session_id="sess-a", pid=100, process_start_time="start-100", pgid=100)


def _store(tmp_path: Path):
    return make_store(f"sqlite:///{tmp_path / 'runner.db'}")


def _seed_running_lease(
    store: SqlAlchemyRunnerStore,
    *,
    chunk: str = "ch_1",
    lease: str = "lease_1",
    pid: int = 100,
    start: str = "start-100",
    session: str = "sess-a",
    epoch: int = 1,
    created: datetime = _NOW,
    spawned: datetime | None = None,
) -> None:
    """A build lease spawned into env e1, plus its binding — the worker in flight at crash time."""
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
                created_at=created,
            )
        )
    )
    store.record_spawn(
        lease,
        pid=pid,
        process_start_time=start,
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, session),
        spawned_at=spawned or created,
    )
    store.record_binding(chunk_id=chunk, environment_id="e1", workdir="/ws/e1", bound_at=created, workspace_id="ws1")


def _crashed_at(store: SqlAlchemyRunnerStore, when: datetime) -> None:
    """Stamp the daemon's last liveness beat — the crash-time reference the scan reads back."""
    store.record_daemon_liveness(alive_at=when)


# --------------------------------------------------------------------------- #
# Marking — startup crash detection


def test_marks_worker_killed_mid_work(tmp_path: Path):
    """Dead pid, no session-end, fresh heartbeat → a crash to resume in place."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    store.record_heartbeat(lease_id="lease_1", beat_at=_NOW)  # was actively working when killed

    marked = ResumeIntents(make_stores(store)).mark_crashed(
        liveness=store, process=FakeProbe(alive=set()), now=_NOW, stale_after=HUNG_AFTER
    )

    assert marked == 1
    assert store.resume_intent_lease_ids() == {"lease_1"}


def test_skips_worker_that_declared_done(tmp_path: Path):
    """A dead pid **with** a recorded session-end is a clean exit ADVANCE judges — never resumed."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    store.record_heartbeat(lease_id="lease_1", beat_at=_NOW)
    store.record_session_end(lease_id="lease_1", ended_at=_NOW)  # the worker declared done

    marked = ResumeIntents(make_stores(store)).mark_crashed(
        liveness=store, process=FakeProbe(alive=set()), now=_NOW, stale_after=HUNG_AFTER
    )

    assert marked == 0
    assert store.resume_intent_lease_ids() == set()


def test_skips_stalled_worker(tmp_path: Path):
    """A worker already stalled at crash time (stale heartbeat) is not marked — the gap the
    classifier judges is the worker's own idleness, with no outage in it. Where an unmarked
    lease then goes is the loop's business, not this unit's; ``marked`` is all that is pinned."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    store.record_heartbeat(lease_id="lease_1", beat_at=_NOW)  # last tool call, two hours before the crash
    _crashed_at(store, _STALE_LATER)  # daemon still ticking until here

    marked = ResumeIntents(make_stores(store)).mark_crashed(
        liveness=store, process=FakeProbe(alive=set()), now=_STALE_LATER, stale_after=HUNG_AFTER
    )

    assert marked == 0
    assert store.resume_intent_lease_ids() == set()


def test_marks_worker_killed_before_a_long_outage(tmp_path: Path):
    """The reboot case: staleness is judged against the daemon's last liveness beat, not
    the clock at recovery, so a worker beating up to the crash resumes however long down."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    store.record_heartbeat(lease_id="lease_1", beat_at=_NOW)  # actively working when killed
    _crashed_at(store, _NOW)  # daemon died here

    # Back on its feet 90 minutes later — well past HUNG_AFTER (~1h).
    marked = ResumeIntents(make_stores(store)).mark_crashed(
        liveness=store, process=FakeProbe(alive=set()), now=_NOW + timedelta(minutes=90), stale_after=HUNG_AFTER
    )

    assert marked == 1
    assert store.resume_intent_lease_ids() == {"lease_1"}


def test_marks_crash_after_an_earlier_session_ended(tmp_path: Path):
    """A lease that asked a question earlier still crash-resumes: session-end is scoped
    to the spawn it belongs to, not the lease as a whole — a stale session-end fact must
    not permanently disable crash-resume once the lease respawns."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    store.record_session_end(lease_id="lease_1", ended_at=_NOW)  # earlier session exited to ask

    # The answer resumes the same lease under a new pid; the worker gets back to work.
    answered_at = _NOW + timedelta(minutes=30)
    store.record_spawn(
        "lease_1",
        pid=200,
        process_start_time="start-200",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=answered_at,
    )
    store.record_heartbeat(lease_id="lease_1", beat_at=answered_at)
    _crashed_at(store, answered_at)  # then kill -9 lands mid-work

    marked = ResumeIntents(make_stores(store)).mark_crashed(
        liveness=store, process=FakeProbe(alive=set()), now=answered_at, stale_after=HUNG_AFTER
    )

    assert marked == 1
    assert store.resume_intent_lease_ids() == {"lease_1"}


def test_marks_worker_respawned_just_before_the_crash_with_no_beat_of_its_own(tmp_path: Path):
    """A lease resumed after its last heartbeat and killed before its fresh
    worker's first tool call still resumes — the spawn fact, not the stale heartbeat,
    describes the running process."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    store.record_heartbeat(lease_id="lease_1", beat_at=_NOW)  # the pre-park generation's last beat

    respawned_at = _NOW + timedelta(hours=2)  # answered well past the threshold
    store.record_spawn(
        "lease_1",
        pid=200,
        process_start_time="start-200",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=respawned_at,
    )
    crashed_at = respawned_at + timedelta(seconds=30)  # kill -9 lands 30s into the resumed turn
    _crashed_at(store, crashed_at)

    marked = ResumeIntents(make_stores(store)).mark_crashed(
        liveness=store, process=FakeProbe(alive=set()), now=crashed_at, stale_after=HUNG_AFTER
    )

    assert marked == 1
    assert store.resume_intent_lease_ids() == {"lease_1"}


def test_still_skips_a_worker_whose_newest_spawn_is_also_stale(tmp_path: Path):
    """The skip the classifier was written for survives: when the newest **spawn** and the
    newest beat both predate the crash by more than the threshold, the worker really had
    wedged, and resuming it would only wedge it again."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    store.record_heartbeat(lease_id="lease_1", beat_at=_NOW)
    respawned_at = _NOW + timedelta(minutes=1)
    store.record_spawn(
        "lease_1",
        pid=200,
        process_start_time="start-200",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=respawned_at,
    )
    crashed_at = respawned_at + HUNG_AFTER + timedelta(minutes=1)
    _crashed_at(store, crashed_at)

    marked = ResumeIntents(make_stores(store)).mark_crashed(
        liveness=store, process=FakeProbe(alive=set()), now=crashed_at, stale_after=HUNG_AFTER
    )

    assert marked == 0
    assert store.resume_intent_lease_ids() == set()


def test_skips_worker_that_declared_done_in_its_current_spawn(tmp_path: Path):
    """The scoping cuts only one way: a session-end *after* the current spawn still means done."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    respawned_at = _NOW + timedelta(minutes=30)
    store.record_spawn(
        "lease_1",
        pid=200,
        process_start_time="start-200",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=respawned_at,
    )
    store.record_heartbeat(lease_id="lease_1", beat_at=respawned_at)
    store.record_session_end(
        lease_id="lease_1", ended_at=respawned_at + timedelta(minutes=1)
    )  # this spawn declared done
    _crashed_at(store, respawned_at + timedelta(minutes=2))

    marked = ResumeIntents(make_stores(store)).mark_crashed(
        liveness=store, process=FakeProbe(alive=set()), now=respawned_at + timedelta(minutes=2), stale_after=HUNG_AFTER
    )

    assert marked == 0
    assert store.resume_intent_lease_ids() == set()


def test_skips_orphaned_but_alive_worker(tmp_path: Path):
    """A running lease whose worker process is still alive gets no resume intent."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    store.record_heartbeat(lease_id="lease_1", beat_at=_NOW)

    marked = ResumeIntents(make_stores(store)).mark_crashed(
        liveness=store, process=FakeProbe(alive={(100, "start-100")}), now=_NOW, stale_after=HUNG_AFTER
    )

    assert marked == 0
    assert store.resume_intent_lease_ids() == set()


def test_skips_parked_pending_and_unspawned(tmp_path: Path):
    """The same non-crash shapes the graceful marker skips: dormant / already-elicited / never-spawned."""
    store = _store(tmp_path)
    # Parked (dormant on a question) — its resume is the answer, not a restart.
    _seed_running_lease(store, chunk="ch_park", lease="lease_park")
    record_ask_in_unit(
        store,
        lease_id="lease_park",
        chunk_id="ch_park",
        question_id="qn_1",
        question="Q",
        options=[],
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        asked_at=_NOW,
    )
    store.record_park(lease_id="lease_park", chunk_id="ch_park", question_id="qn_1", parked_at=_NOW)
    # Pending — its completion is already buffered, awaiting flush.
    _seed_running_lease(store, chunk="ch_pending", lease="lease_pending")
    store.enqueue_outbound(
        kind="completion.submitted", chunk_id="ch_pending", lease_id="lease_pending", payload="{}", created_at=_NOW
    )
    # Unspawned — minted, never reached spawn-return, so nothing to resume.
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_orphan",
                chunk_id="ch_orphan",
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
                epoch=1,
                retries_max=2,
                created_at=_NOW,
            )
        )
    )

    marked = ResumeIntents(make_stores(store)).mark_crashed(
        liveness=store, process=FakeProbe(alive=set()), now=_NOW, stale_after=HUNG_AFTER
    )

    assert marked == 0
    assert store.resume_intent_lease_ids() == set()


def test_skips_a_lease_with_an_in_flight_elicitation(tmp_path: Path):
    """On the ungraceful crash-recovery path too: a lease whose
    exited worker's verdict elicitation is already in flight is not this scan's to mark — a
    crash-orphan resume here would leave the elicitation's own stale record misread as the
    resumed generation's verdict once it later collects."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    store.record_elicitation_launch("lease_1", 1, output_path="/tmp/lease_1.1.0.elicitation", at=_NOW)

    marked = ResumeIntents(make_stores(store)).mark_crashed(
        liveness=store, process=FakeProbe(alive=set()), now=_NOW, stale_after=HUNG_AFTER
    )

    assert marked == 0
    assert store.resume_intent_lease_ids() == set()


# --------------------------------------------------------------------------- #
# Hand-off — the marked lease flows through the existing RESUME step


def test_marked_crash_lease_resumes_in_place(tmp_path: Path):
    """A crash-marked lease re-attaches under the same lease/epoch/session — only the pid rewritten, no retry."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    store.record_heartbeat(lease_id="lease_1", beat_at=_NOW)
    ResumeIntents(make_stores(store)).mark_crashed(
        liveness=store, process=FakeProbe(alive=set()), now=_NOW, stale_after=HUNG_AFTER
    )

    hub = FakeHub()
    hub.chunks["ch_1"] = running_chunk()
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    harness.resume_pid = 4321
    probe = FakeProbe(alive={(4321, "start-4321")})  # the survivor is already gone; the resumed pid is live
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=probe)

    Resume(ctx).run()

    assert harness.resumed == [
        ("/ws/e1", "sess-a", "# The supervisor restarted; continue your task where you left off.")
    ]
    lease = store.active_lease("lease_1")
    assert lease is not None
    assert (lease.lease_id, lease.epoch, lease.session_id, lease.pid) == ("lease_1", 1, "sess-a", 4321)
    assert store.attempt_count("ch_1", "nd_build") == 1  # no retry consumed
    assert store.resume_intent_lease_ids() == set()  # intent consumed


def test_crash_resumed_lease_is_not_judged_by_advance(tmp_path: Path):
    """Over a full tick, RESUME re-attaches the crash lease before ADVANCE could fail it verdict-less."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    store.record_heartbeat(lease_id="lease_1", beat_at=_NOW)
    ResumeIntents(make_stores(store)).mark_crashed(
        liveness=store, process=FakeProbe(alive=set()), now=_NOW, stale_after=HUNG_AFTER
    )

    hub = FakeHub()
    hub.chunks["ch_1"] = running_chunk()
    harness = FakeHarness(handle=_HANDLE, verdict="pass", resume_process_start_time="start-4321")
    harness.resume_pid = 4321
    probe = FakeProbe(alive={(4321, "start-4321")})
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=probe)

    tick(ctx)

    assert harness.judged == []  # never elicited a verdict
    assert [f for f in store.pending_outbound() if f.kind == "completion.submitted"] == []
    lease = store.active_lease("lease_1")
    assert lease is not None and lease.pid == 4321


@pytest.mark.parametrize(("idle_seconds", "marked"), [(119, 1), (121, 0)])
def test_marking_judges_idleness_at_the_crash_by_the_cutoff_it_is_given(
    tmp_path: Path, idle_seconds: int, marked: int
) -> None:
    store = _store(tmp_path)
    _seed_running_lease(store)
    store.record_heartbeat(lease_id="lease_1", beat_at=_NOW)
    crashed_at = _NOW + timedelta(seconds=idle_seconds)
    _crashed_at(store, crashed_at)

    found = ResumeIntents(make_stores(store)).mark_crashed(
        liveness=store, process=FakeProbe(alive=set()), now=crashed_at, stale_after=timedelta(seconds=120)
    )

    assert found == marked
