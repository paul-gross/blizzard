"""The detached judgement-elicitation launch/collect shape — unit tier.

A launch is one pass, a collect is a later one, and a still-running elicitation is
passed over untouched. A lost elicitation relaunches without consuming a retry,
abandons past its staleness bound, and every lease-closing path kills what it left running.
"""

from __future__ import annotations

import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tests.support.runner_fakes import (
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    SqlAlchemyRunnerStore,
    claimed_outcome,
    make_context,
    make_envelope,
    make_store,
)
from tests.support.runner_mint import new_mint
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.harness.usage import UsageLimit
from winter_fleet.runner.leases.elicitation import (
    ElicitationNotRecorded,
    ElicitationVerb,
    PendingElicitation,
)
from winter_fleet.runner.leases.model import Lease, NewLease
from winter_fleet.runner.lifecycle.attempt import Attempt
from winter_fleet.runner.lifecycle.dormant import DormantSession
from winter_fleet.runner.lifecycle.judgement.judgement import Judgement, KnownElicitation
from winter_fleet.runner.lifecycle.spawn import Spawner
from winter_fleet.runner.loop.context import LoopContext
from winter_fleet.runner.loop.steps import Advance
from winter_fleet.runner.node_steps.chunk_state import ChunkState
from winter_fleet.runner.throttle.usage_limits import FloorClear

_NOW = datetime(2026, 7, 13, 12, 0, 0, tzinfo=UTC)
#: A configured bound well under the 900-second default, so the bound the collector holds to is the runner's own.
_STALE_AFTER_SECONDS = 120
_BOUND = timedelta(seconds=_STALE_AFTER_SECONDS)
_CHOICES = [("pass", "meets criteria"), ("fail", "does not")]
_HANDLE = WorkerHandle(session_id="sess-a", pid=100, process_start_time="start-100", pgid=100)


def _store(tmp_path: Path):
    return make_store(f"sqlite:///{tmp_path / 'runner.db'}")


def _build_envelope(chunk: str = "ch_1"):
    return make_envelope(chunk, "build", node_id="nd_build", choices=_CHOICES)


def _seed_running_lease(
    store: SqlAlchemyRunnerStore,
    *,
    chunk: str = "ch_1",
    lease: str = "lease_1",
    pid: int = 100,
    start: str = "start-100",
    session: str = "sess-a",
    epoch: int = 1,
) -> None:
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
                created_at=_NOW,
            )
        )
    )
    store.record_spawn(
        lease,
        pid=pid,
        process_start_time=start,
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, session),
        spawned_at=_NOW,
    )
    store.record_binding(chunk_id=chunk, environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="default")


def _ctx(
    store: SqlAlchemyRunnerStore, *, harness: FakeHarness, probe: FakeProbe, clock: FixedClock | None = None
) -> LoopContext:
    hub = FakeHub()
    hub.envelopes["ch_1"] = _build_envelope()
    hub.claim_outcome = claimed_outcome("ch_1", _build_envelope())
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=harness,
        probe=probe,
        clock=clock or FixedClock(_NOW),
    )
    return replace(ctx, config=replace(ctx.config, judgement_verdict_stale_after_seconds=_STALE_AFTER_SECONDS))


def test_advance_launches_then_collects_across_two_passes(tmp_path: Path):
    store = _store(tmp_path)
    _seed_running_lease(store)
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = _ctx(store, harness=harness, probe=FakeProbe())  # worker pid 100 not alive — exited

    Advance(ctx).run()  # launch only

    assert len(harness.judged) == 1
    elicitation = store.in_flight_elicitation("lease_1", 1)
    assert elicitation is not None
    assert elicitation.pid == 8888  # FakeHarness's default judge pid
    assert [b.kind for b in store.pending_outbound()] == ["lease.minted"]  # nothing else buffered yet — not collected

    Advance(ctx).run()  # collect — the fake elicitation pid reads dead by default

    assert store.in_flight_elicitation("lease_1", 1) is None
    kinds = [b.kind for b in store.pending_outbound()]
    assert "completion.submitted" in kinds


@pytest.mark.parametrize(
    ("workspace", "environments", "launches"),
    [
        ("default", ["e1"], True),
        ("default", ["e1", "e2"], False),
        ("other", ["e1"], False),
        ("default", None, False),
        (None, ["e1"], False),
    ],
)
def test_judge_launch_requires_the_complete_authoritative_route(
    tmp_path: Path, workspace: str | None, environments: list[str] | None, launches: bool
) -> None:
    store = _store(tmp_path)
    _seed_running_lease(store)
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    hub = FakeHub()
    hub.envelopes["ch_1"] = _build_envelope()
    hub.chunks["ch_1"] = ChunkState(
        chunk_id="ch_1",
        status=ChunkStatus.RUNNING,
        route_runner_id="r1",
        route_workspace_id=workspace,
        route_environment_ids=environments,
        latest_epoch=1,
    )
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=FakeProbe())

    Advance(ctx).run()

    assert bool(harness.judged) is launches
    assert (store.in_flight_elicitation("lease_1", 1) is not None) is launches


def test_judge_launch_waits_when_route_is_unreadable(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _seed_running_lease(store)
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    hub = FakeHub()
    hub.envelopes["ch_1"] = _build_envelope()
    hub.down = True
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=FakeProbe())

    Advance(ctx).run()

    assert not harness.judged
    assert store.in_flight_elicitation("lease_1", 1) is None


def test_a_started_record_write_that_raises_kills_the_still_unconfirmed_elicitation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The mirror for a judge launch: a plain exception writing the durable
    ``record_elicitation_started`` row must not leave the trampoline parked forever with
    nothing durable for `collect` to find — `Judgement._elicit` kills the group itself."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    probe = FakeProbe()
    ctx = _ctx(store, harness=harness, probe=probe)

    def _raise(*args: object, **kwargs: object) -> None:
        raise RuntimeError("durable write failed")

    monkeypatch.setattr(store, "record_elicitation_started", _raise)

    with pytest.raises(RuntimeError, match="durable write failed"):
        Advance(ctx).run()

    assert probe.killed_groups == [8888]  # FakeHarness's default judge pid/pgid
    elicitation = store.in_flight_elicitation("lease_1", 1)
    # The launch row landed before the process even started; the failed write is the one
    # that would have filled in its pid/pgid — never confirmed, so it never does.
    assert elicitation is not None and elicitation.pid is None


def test_collect_passes_over_a_still_running_elicitation(tmp_path: Path):
    store = _store(tmp_path)
    _seed_running_lease(store)
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    probe = FakeProbe()
    hub = FakeHub()
    hub.envelopes["ch_1"] = _build_envelope()
    hub.claim_outcome = claimed_outcome("ch_1", _build_envelope())
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=probe)

    Advance(ctx).run()  # launch
    elicitation = store.in_flight_elicitation("lease_1", 1)
    assert elicitation is not None and elicitation.pid is not None
    probe.alive = {(elicitation.pid, elicitation.process_start_time)}  # now script it as running
    envelope_calls_before = len(hub.get_envelope_calls)

    Advance(ctx).run()  # would-be collect pass — must be a no-op

    assert store.in_flight_elicitation("lease_1", 1) is not None
    assert [b.kind for b in store.pending_outbound()] == ["lease.minted"]
    # Hoist: a live, still-pending elicitation collects nothing on this pass, so it
    # must never pay for `Judgement.of`'s envelope fetch — `collect` would early-return anyway.
    assert len(hub.get_envelope_calls) == envelope_calls_before


def test_lost_elicitation_relaunches_without_consuming_a_retry(tmp_path: Path):
    store = _store(tmp_path)
    _seed_running_lease(store)
    harness = FakeHarness(handle=_HANDLE, verdict="pass", judge_output="")  # writes nothing readable
    ctx = _ctx(store, harness=harness, probe=FakeProbe())

    Advance(ctx).run()  # launch
    Advance(ctx).run()  # collect finds no output — lost, relaunches

    assert len(harness.judged) == 2  # the relaunch is a second `judge` call
    elicitation = store.in_flight_elicitation("lease_1", 1)
    assert elicitation is not None
    assert elicitation.relaunch_count == 1
    assert elicitation.first_launched_at == _NOW  # the baseline never resets
    # No retry consumed: still the one and only attempt for this lease/node.
    assert store.attempt_count("ch_1", "nd_build") == 1


def test_lost_judge_waits_without_relaunch_writes_when_route_becomes_incomplete(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _seed_running_lease(store)
    harness = FakeHarness(handle=_HANDLE, verdict="pass", judge_output="")
    hub = FakeHub()
    hub.envelopes["ch_1"] = _build_envelope()
    ctx = make_context(store, hub=hub, provider=FakeProvider({"e1": "/ws/e1"}), harness=harness, probe=FakeProbe())
    Advance(ctx).run()
    before = store.in_flight_elicitation("lease_1", 1)
    assert before is not None
    hub.chunks["ch_1"] = ChunkState(
        chunk_id="ch_1",
        status=ChunkStatus.RUNNING,
        route_runner_id="r1",
        route_workspace_id="default",
        route_environment_ids=["e1", "e2"],
        latest_epoch=1,
    )
    ctx.chunk_views.invalidate("ch_1")

    Advance(ctx).run()

    assert len(harness.judged) == 1
    assert store.in_flight_elicitation("lease_1", 1) == before


def test_elicitation_past_staleness_bound_fails_the_attempt(tmp_path: Path):
    store = _store(tmp_path)
    _seed_running_lease(store)
    harness = FakeHarness(handle=_HANDLE, verdict="pass", judge_output="")
    clock = FixedClock(_NOW)
    ctx = _ctx(store, harness=harness, probe=FakeProbe(), clock=clock)

    Advance(ctx).run()  # launch
    clock.advance(_BOUND + timedelta(seconds=1))
    Advance(ctx).run()  # collect finds it lost, past the bound — fails the attempt

    assert store.in_flight_elicitation("lease_1", 1) is None
    assert store.active_lease("lease_1") is None  # closed
    # Retried (within budget): a fresh lease/epoch picks the node back up.
    fresh = store.active_lease_for_chunk("ch_1")
    assert fresh is not None and fresh.epoch == 2


def test_a_hung_elicitation_past_staleness_fails_even_while_alive(tmp_path: Path):
    """Staleness is checked before liveness, so a process that never exits is
    still bounded, not just a lost-and-empty one — a genuine hang cannot pin the lease
    forever."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    probe = FakeProbe()
    clock = FixedClock(_NOW)
    ctx = _ctx(store, harness=harness, probe=probe, clock=clock)

    Advance(ctx).run()  # launch
    elicitation = store.in_flight_elicitation("lease_1", 1)
    assert elicitation is not None and elicitation.pid is not None
    probe.alive = {(elicitation.pid, elicitation.process_start_time)}  # still running — hung
    clock.advance(_BOUND + timedelta(seconds=1))

    Advance(ctx).run()  # collect — past the bound even though the process is still alive

    assert elicitation.pgid in probe.killed_groups  # the hung process is killed, not merely ignored
    assert store.in_flight_elicitation("lease_1", 1) is None
    assert store.active_lease("lease_1") is None  # closed


def test_usage_limited_judge_elicitation_observed_past_staleness_still_pauses_not_fails(tmp_path: Path):
    """An exited elicitation is classified for a usage limit AHEAD
    of the staleness bound — a delayed tick or a runner outage that only gets around to
    observing the exit after the bound must still pause, never fail the attempt,
    exactly the regression this exists to prevent."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    limit = UsageLimit(resets_at=None, detail="You've hit your session limit")
    # 1st classify call: the worker's own, must read unlimited so the judge launches; 2nd: the judge's.
    harness = FakeHarness(handle=_HANDLE, verdict="pass", usage_limit=limit, usage_limit_from_call=2)
    clock = FixedClock(_NOW)
    ctx = _ctx(store, harness=harness, probe=FakeProbe(), clock=clock)

    Advance(ctx).run()  # launch
    clock.advance(_BOUND + timedelta(seconds=1))
    Advance(ctx).run()  # collect — exited long ago, but classified before the staleness check

    assert store.local_paused() is False  # marked, never braked
    assert store.latest_usage_limit_mark() is not None
    assert store.pause_parked_lease_ids() == {"lease_1"}
    assert store.in_flight_elicitation("lease_1", 1) is not None  # left standing for on_unpause
    lease = store.active_lease("lease_1")
    assert lease is not None and lease.epoch == 1  # not closed, not failed, no retry consumed
    assert store.attempt_count("ch_1", "nd_build") == 1


def test_a_judge_launch_records_its_own_process_group_and_is_group_killed(tmp_path: Path):
    """A judge launch's own process group is durable the moment it starts, and a lease
    closing on top of it group-kills rather than merely killing the bare pid — the same
    ownership a fresh spawn or resume gets, reaching an elicitation's own descendants too."""
    store = _store(tmp_path)
    _seed_running_lease(store)  # the lease's own worker: pid 100, no recorded group
    harness = FakeHarness(handle=_HANDLE, verdict="pass", judge_pid=200, judge_pgid=200)
    probe = FakeProbe()
    ctx = _ctx(store, harness=harness, probe=probe)

    Advance(ctx).run()  # launch
    elicitation = store.in_flight_elicitation("lease_1", 1)
    assert elicitation is not None and elicitation.pid is not None and elicitation.pgid == 200
    probe.alive = {(elicitation.pid, elicitation.process_start_time)}  # the judge is still running
    lease = store.active_lease("lease_1")
    assert lease is not None

    Attempt(ctx, lease).abandon(via="test")

    assert 200 in probe.killed_groups
    assert 200 not in probe.killed  # group-killed, never also plain-pid-killed


def test_unusable_output_relaunches_without_consuming_a_retry(tmp_path: Path):
    """A process killed mid-write (an OOM, a `kill -9`) can leave a non-empty but
    malformed reply — no result envelope at all — which is a lost elicitation exactly like
    an empty one, not a verdict-less reply that would consume a retry."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    harness = FakeHarness(
        handle=_HANDLE, verdict="pass", judge_output="not json, cut off mid-", judge_output_usable=False
    )
    ctx = _ctx(store, harness=harness, probe=FakeProbe())

    Advance(ctx).run()  # launch
    Advance(ctx).run()  # collect finds unusable output — lost, relaunches

    assert len(harness.judged) == 2  # the relaunch is a second `judge` call
    elicitation = store.in_flight_elicitation("lease_1", 1)
    assert elicitation is not None
    assert elicitation.relaunch_count == 1
    assert store.attempt_count("ch_1", "nd_build") == 1  # no retry consumed


def test_closing_a_lease_kills_its_in_flight_elicitation(tmp_path: Path):
    store = _store(tmp_path)
    _seed_running_lease(store)
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    probe = FakeProbe()
    ctx = _ctx(store, harness=harness, probe=probe)

    Advance(ctx).run()  # launch
    elicitation = store.in_flight_elicitation("lease_1", 1)
    assert elicitation is not None and elicitation.pid is not None
    probe.alive = {(elicitation.pid, elicitation.process_start_time)}

    lease = store.active_lease("lease_1")
    assert lease is not None
    Attempt(ctx, lease).abandon(via="test")

    assert elicitation.pgid in probe.killed_groups
    assert store.in_flight_elicitation("lease_1", 1) is None


def test_pause_park_interrupts_the_in_flight_elicitation_and_the_later_unpause_clears_it_first(tmp_path: Path):
    """Parking on an operator pause interrupts the elicitation
    rather than killing it, and names it on the park; once it has exited, the unpause
    clears the record before re-minting, so nothing is left in flight to race."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    probe = FakeProbe()
    ctx = _ctx(store, harness=harness, probe=probe)

    Advance(ctx).run()  # launch
    elicitation = store.in_flight_elicitation("lease_1", 1)
    assert elicitation is not None and elicitation.pid is not None
    probe.alive = {(elicitation.pid, elicitation.process_start_time)}

    lease = store.active_lease("lease_1")
    assert lease is not None
    Attempt(ctx, lease).park_paused(via="test")

    assert probe.interrupted_groups == [elicitation.pgid]
    assert probe.killed_groups == []
    assert store.in_flight_elicitation("lease_1", 1) is not None
    park = store.open_pause_parks()["lease_1"]
    assert park.interrupted_elicitation_id == elicitation.id

    # The elicitation exits on its SIGINT; the unpause clears its record, then re-mints.
    probe.alive = set()
    parked_lease = store.active_lease("lease_1")
    assert parked_lease is not None
    DormantSession(ctx, parked_lease).on_unpause(
        park,
        elicitation,
        bindings=store.bindings_for_chunk("ch_1"),
        ask_parked=False,
        brakes=Spawner(ctx).brakes(),
    )
    assert store.in_flight_elicitation("lease_1", 1) is None
    assert store.active_lease("lease_1") is not None
    # The cleared record is not read back as a standing judge park: the worker wakes, no judge relaunches.
    assert len(harness.resumed) == 1
    assert store.in_flight_elicitation("lease_1", 1) is None


def test_preempt_kills_the_in_flight_elicitation(tmp_path: Path):
    store = _store(tmp_path)
    _seed_running_lease(store)
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    probe = FakeProbe()
    ctx = _ctx(store, harness=harness, probe=probe)

    Advance(ctx).run()  # launch
    elicitation = store.in_flight_elicitation("lease_1", 1)
    assert elicitation is not None and elicitation.pid is not None
    probe.alive = {(elicitation.pid, elicitation.process_start_time)}

    lease = store.active_lease("lease_1")
    assert lease is not None
    Attempt(ctx, lease).preempt(via="test")

    assert elicitation.pgid in probe.killed_groups
    assert store.in_flight_elicitation("lease_1", 1) is None


def test_started_on_an_absent_record_is_refused_by_the_store(tmp_path: Path):
    """No record stands for the pair: filling in a pid would silently write nothing and
    leave a judge the runner cannot track, so the store refuses instead."""
    store = _store(tmp_path)
    with pytest.raises(ElicitationNotRecorded) as refused:
        store.record_elicitation_started("lease_1", 1, pid=100, process_start_time="start-100", pgid=100)
    assert refused.value.verb is ElicitationVerb.STARTED
    assert store.in_flight_elicitation("lease_1", 1) is None


def test_relaunch_on_an_absent_record_is_refused_by_the_store(tmp_path: Path):
    store = _store(tmp_path)
    with pytest.raises(ElicitationNotRecorded) as refused:
        store.record_elicitation_relaunch("lease_1", 1, output_path="/tmp/x.1.elicitation")
    assert refused.value.verb is ElicitationVerb.RELAUNCH
    assert store.in_flight_elicitation("lease_1", 1) is None


def test_a_record_cleared_under_a_launch_reaps_the_judge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The record vanishes between the launch row and the started write: the store's refusal
    reaches `_elicit`'s kill-and-raise, so the judge it just launched is group-killed."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    probe = FakeProbe()
    ctx = _ctx(store, harness=harness, probe=probe)
    started = store.record_elicitation_started

    def _cleared_first(
        lease_id: str, epoch: int, *, pid: int, process_start_time: str, pgid: int | None = None
    ) -> None:
        store.clear_elicitation(lease_id, epoch)
        started(lease_id, epoch, pid=pid, process_start_time=process_start_time, pgid=pgid)

    monkeypatch.setattr(store, "record_elicitation_started", _cleared_first)

    with pytest.raises(ElicitationNotRecorded):
        Advance(ctx).run()

    assert probe.killed_groups == [8888]
    assert store.in_flight_elicitation("lease_1", 1) is None


def test_a_judge_resume_launches_over_the_standing_record_and_sweeps_its_files(tmp_path: Path):
    """A launch over a standing record is legal and restarts the bound; the prior record's
    output files — every attempt it relaunched into — are swept before it is replaced."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    clock = FixedClock(_NOW + _BOUND + timedelta(minutes=5))
    ctx = _ctx(store, harness=harness, probe=FakeProbe(), clock=clock)
    files = ctx.elicitation_files
    first, second = files.output_path("lease_1", 1, attempt=0), files.output_path("lease_1", 1, attempt=1)
    store.record_elicitation_launch("lease_1", 1, output_path=first, at=_NOW)
    store.record_elicitation_relaunch("lease_1", 1, output_path=second)
    for path in (first, second):
        with open(path, "w", encoding="utf-8") as f:
            f.write("usage limit reached")

    lease = store.active_lease("lease_1")
    assert lease is not None
    judgement = Judgement.of(ctx, lease)
    assert judgement is not None
    judgement.resume()

    record = store.in_flight_elicitation("lease_1", 1)
    assert record is not None
    assert (record.relaunch_count, record.first_launched_at.replace(tzinfo=UTC)) == (0, clock.now())
    assert not os.path.exists(second)
    assert harness.judge_output_paths == [first]  # relaunched fresh into attempt 0
    assert not record.stale(clock.now(), stale_after=_BOUND)


def test_a_judge_launch_uses_the_callers_generation_and_elicitation_reads_over_the_stores(tmp_path: Path):
    """The reads the caller hands `Judgement.of` stand in for the store's: the judge boundary
    opens under the passed generation, and a passed "no record" sweeps none of the files the
    store's own standing record still owns."""
    store = _store(tmp_path)
    _seed_running_lease(store)  # one spawn — the store's generation is 1
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = _ctx(store, harness=harness, probe=FakeProbe())
    files = ctx.elicitation_files
    first, second = files.output_path("lease_1", 1, attempt=0), files.output_path("lease_1", 1, attempt=1)
    store.record_elicitation_launch("lease_1", 1, output_path=first, at=_NOW)
    store.record_elicitation_relaunch("lease_1", 1, output_path=second)
    with open(second, "w", encoding="utf-8") as f:
        f.write("usage limit reached")

    lease = store.active_lease("lease_1")
    assert lease is not None
    judgement = Judgement.of(ctx, lease, generation=5, known_elicitation=KnownElicitation(standing=None))
    assert judgement is not None
    judgement.resume()

    boundaries = ctx.stores.invocation_boundaries.open_boundaries_for_lease("lease_1")
    assert [b.generation for b in boundaries] == [5]
    assert os.path.exists(second)  # the store's record was never consulted, so never swept


def _usage_limit_judge_park(tmp_path: Path):
    """A lease parked on its judge elicitation's usage limit, with that record left standing."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    limit = UsageLimit(resets_at=None, detail="You've hit your session limit")
    harness = FakeHarness(handle=_HANDLE, verdict="pass", usage_limit=limit, usage_limit_from_call=2)
    probe = FakeProbe()
    ctx = _ctx(store, harness=harness, probe=probe)
    Advance(ctx).run()  # launch
    Advance(ctx).run()  # collect — the judge hit its limit: pause-parked, record standing
    elicitation = store.in_flight_elicitation("lease_1", 1)
    assert elicitation is not None
    lease = store.active_lease("lease_1")
    assert lease is not None
    # The runner names no subscription: the operator clears its own floor.
    ctx.stores.usage_limits.record_floor_clear(FloorClear(cleared_at=_NOW, by="operator"))
    return store, harness, probe, ctx, lease, elicitation


def _unpause(
    ctx: LoopContext, store: SqlAlchemyRunnerStore, lease: Lease, elicitation: PendingElicitation | None
) -> None:
    DormantSession(ctx, lease).on_unpause(
        store.open_pause_parks()["lease_1"],
        elicitation,
        bindings=store.bindings_for_chunk("ch_1"),
        ask_parked=False,
        brakes=Spawner(ctx).brakes(),
    )


def test_unpausing_a_judge_usage_limit_park_relaunches_the_judge_not_the_worker(tmp_path: Path):
    store, harness, _, ctx, lease, elicitation = _usage_limit_judge_park(tmp_path)

    _unpause(ctx, store, lease, elicitation)

    assert len(harness.judged) == 2  # a fresh elicitation over the standing record
    assert harness.resumed == []
    assert store.pause_parked_lease_ids() == set()


def test_unpausing_over_another_epochs_elicitation_wakes_the_worker_instead(tmp_path: Path):
    """A record from another epoch is not this lease's judge park, so it stands for nothing."""
    store, harness, _, ctx, lease, elicitation = _usage_limit_judge_park(tmp_path)

    _unpause(ctx, store, lease, replace(elicitation, epoch=lease.epoch + 1))

    assert len(harness.judged) == 1  # no judge relaunch
    assert len(harness.resumed) == 1


def test_unpausing_while_the_worker_is_still_alive_leaves_the_park_untouched(tmp_path: Path):
    store, harness, probe, ctx, lease, _ = _usage_limit_judge_park(tmp_path)
    probe.alive = {(100, "start-100")}  # the interrupted worker has not exited yet

    _unpause(ctx, store, lease, None)

    assert (len(harness.judged), harness.resumed) == (1, [])
    assert store.pause_parked_lease_ids() == {"lease_1"}


def test_unpausing_while_the_named_elicitation_is_still_alive_leaves_it_standing(tmp_path: Path):
    store = _store(tmp_path)
    _seed_running_lease(store)
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    probe = FakeProbe()
    ctx = _ctx(store, harness=harness, probe=probe)
    Advance(ctx).run()  # launch
    elicitation = store.in_flight_elicitation("lease_1", 1)
    assert elicitation is not None and elicitation.pid is not None
    probe.alive = {(elicitation.pid, elicitation.process_start_time)}
    lease = store.active_lease("lease_1")
    assert lease is not None
    Attempt(ctx, lease).park_paused(via="test")  # names the elicitation, which ignores its SIGINT

    _unpause(ctx, store, lease, elicitation)

    assert (len(harness.judged), harness.resumed) == (1, [])
    assert store.in_flight_elicitation("lease_1", 1) is not None
    assert store.pause_parked_lease_ids() == {"lease_1"}


def test_a_lost_elicitation_under_the_configured_bound_relaunches(tmp_path: Path):
    """Short of the runner's configured bound, an exited elicitation with no output relaunches into a fresh attempt
    rather than failing the lease."""
    store = _store(tmp_path)
    _seed_running_lease(store)
    harness = FakeHarness(handle=_HANDLE, verdict="pass", judge_output="")
    clock = FixedClock(_NOW)
    ctx = _ctx(store, harness=harness, probe=FakeProbe(), clock=clock)

    Advance(ctx).run()  # launch
    clock.advance(_BOUND - timedelta(seconds=1))
    Advance(ctx).run()  # collect finds it lost, under the bound — relaunches

    record = store.in_flight_elicitation("lease_1", 1)
    assert record is not None and record.relaunch_count == 1
    assert store.active_lease("lease_1") is not None
