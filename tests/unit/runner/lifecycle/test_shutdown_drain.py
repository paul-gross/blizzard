"""The graceful-shutdown worker drain — ``ShutdownDrain`` on its own, driven
entirely off a virtual clock, a scripted probe, and a recording sleep. No real process:
``tests/unit/runner/process/test_liveness.py`` proves ``interrupt_group`` against one instead."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Unpack

from tests.support.factory_fields import LeaseFields
from tests.support.runner_fakes import FakeProbe
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.runner.leases.model import Lease
from winter_fleet.runner.lifecycle.shutdown_drain import ShutdownDrain

_NOW = datetime(2026, 7, 13, 12, 0, 0, tzinfo=UTC)


def _lease_record(**overrides: Unpack[LeaseFields]) -> Lease:
    fields: LeaseFields = {
        "lease_id": "lease_1",
        "chunk_id": "ch_1",
        "graph_id": "gr_1",
        "node_id": "nd_build",
        "node_name": "build",
        "epoch": 1,
        "retries_max": 2,
        "created_at": _NOW,
        "pid": 100,
        "process_start_time": "start-100",
        "session_id": "sess-a",
        "pgid": 100,
    }
    fields.update(overrides)
    return Lease(**fields)


def _ignore(lease: Lease) -> None:
    del lease


def test_drain_of_no_marked_leases_signals_and_sleeps_nothing() -> None:
    probe = FakeProbe()
    sleeps: list[float] = []

    ShutdownDrain(
        process=probe, clock=FixedClock(_NOW), sleep=sleeps.append, orphan=_ignore, deadline_seconds=60.0
    ).run([])

    assert probe.interrupted_groups == []
    assert sleeps == []


def test_drain_interrupts_the_marked_groups_pgid_and_stops_once_it_exits() -> None:
    """A worker that exits on its own SIGINT is never SIGKILLed — the poll that observes
    it gone is the drain's last one."""
    probe = FakeProbe(alive={(100, "start-100")}, groups_alive={100})
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        probe.groups_alive.discard(100)  # the worker exits on the SIGINT this drain just sent

    ShutdownDrain(process=probe, clock=FixedClock(_NOW), sleep=sleep, orphan=_ignore, deadline_seconds=60.0).run(
        [_lease_record()]
    )

    assert probe.interrupted_groups == [100]
    assert probe.killed_groups == []
    assert sleeps == [0.5]


def test_drain_sigkills_a_survivor_once_the_shared_deadline_passes() -> None:
    """A worker that ignores SIGINT is SIGKILLed once the deadline elapses, and the drain
    returns rather than waiting further."""
    probe = FakeProbe(alive={(100, "start-100")}, groups_alive={100})
    clock = FixedClock(_NOW)

    def sleep(seconds: float) -> None:
        clock.advance(timedelta(seconds=seconds))

    ShutdownDrain(process=probe, clock=clock, sleep=sleep, orphan=_ignore, deadline_seconds=1.0).run([_lease_record()])

    assert probe.interrupted_groups == [100]
    assert probe.killed_groups == [100]


def test_drain_skips_a_lease_with_no_recorded_pgid() -> None:
    """A lease with no recorded `pgid` has no group to signal, so the drain neither
    interrupts nor kills anything for it, and never sleeps."""
    probe = FakeProbe(alive={(100, "start-100")})

    def sleep(seconds: float) -> None:
        raise AssertionError("nothing to wait for — must not sleep")

    ShutdownDrain(process=probe, clock=FixedClock(_NOW), sleep=sleep, orphan=_ignore, deadline_seconds=60.0).run(
        [_lease_record(pgid=None)]
    )

    assert probe.interrupted_groups == []
    assert probe.killed_groups == []


def test_drain_never_signals_a_lease_whose_recorded_leader_is_already_dead() -> None:
    """The same leader-identity guard `kill_owned_process` uses: a dead leader means a
    recycled pgid could belong to an unrelated process by now, so it is never signalled —
    even though the group itself still reads alive."""
    probe = FakeProbe(alive=set(), groups_alive={100})

    def sleep(seconds: float) -> None:
        raise AssertionError("nothing was signalled — must not sleep")

    ShutdownDrain(process=probe, clock=FixedClock(_NOW), sleep=sleep, orphan=_ignore, deadline_seconds=60.0).run(
        [_lease_record()]
    )

    assert probe.interrupted_groups == []
    assert probe.killed_groups == []


def test_drain_shares_one_deadline_across_every_marked_worker() -> None:
    """The 60s (here 1s) budget is spent once, not once per worker: a survivor is
    SIGKILLed at the same deadline a faster-exiting sibling never reaches."""
    probe = FakeProbe(alive={(100, "start-100"), (200, "start-200")}, groups_alive={100, 200})
    clock = FixedClock(_NOW)
    calls = 0

    def sleep(seconds: float) -> None:
        nonlocal calls
        calls += 1
        clock.advance(timedelta(seconds=seconds))
        if calls == 1:
            probe.groups_alive.discard(100)  # the first worker exits after the first poll

    leases = [
        _lease_record(),
        _lease_record(lease_id="lease_2", pid=200, process_start_time="start-200", session_id="sess-b", pgid=200),
    ]
    orphaned: list[str] = []
    ShutdownDrain(
        process=probe,
        clock=clock,
        sleep=sleep,
        deadline_seconds=1.0,
        orphan=lambda lease: orphaned.append(lease.lease_id),
    ).run(leases)

    assert set(probe.interrupted_groups) == {100, 200}
    assert probe.killed_groups == [200]  # only the survivor
    assert orphaned == ["lease_2"]  # and only the survivor's session is orphaned
