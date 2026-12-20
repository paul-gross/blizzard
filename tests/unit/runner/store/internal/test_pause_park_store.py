"""The runner-side pause-park store — a separate table pair from park_facts.

``OPEN_PAUSE_PARK`` must use a timestamp-correlated ``NOT EXISTS`` predicate, not a
naive set-difference — the naive form reads a re-parked lease as still resumed. Also
pins the three skip sites (REAP, ``mark_resume_intents``, ``mark_crash_resume_intents``)
that derive from ``parked_lease_ids()``'s union."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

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
from tests.support.takeover_unit import record_ask_in_unit
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.lifecycle.resume_intents import ResumeIntents
from winter_fleet.runner.loop.steps import Reap

_NOW = datetime(2026, 7, 16, 12, 0, 0, tzinfo=UTC)
_HANDLE_PID = 100
_HANDLE_START = "start-100"
_HANDLE = WorkerHandle(session_id="sess-a", pid=_HANDLE_PID, process_start_time=_HANDLE_START, pgid=_HANDLE_PID)


def _store(tmp_path: Path):
    return make_store(f"sqlite:///{tmp_path / 'runner.db'}")


def _seed_spawned_lease(store: SqlAlchemyRunnerStore):
    """An in-flight build lease spawned into env e1 — session-bearing, pid recorded."""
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
        pid=_HANDLE_PID,
        process_start_time=_HANDLE_START,
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
    )
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW)


def _ctx(store: SqlAlchemyRunnerStore, *, probe: FakeProbe | None = None, clock: FixedClock | None = None):
    return make_context(
        store,
        hub=FakeHub(),
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=probe or FakeProbe(),
        clock=clock or FixedClock(_NOW),
    )


def test_repark_after_resume_on_the_same_lease_reads_as_parked(tmp_path: Path):
    """Pause -> resume -> pause again, all on ``lease_1``: the second pause must be
    open, not read as still-resumed by a naive set-difference predicate."""
    store = _store(tmp_path)
    t0 = _NOW
    t1 = _NOW + timedelta(minutes=1)
    t2 = _NOW + timedelta(minutes=2)

    store.record_pause_park(lease_id="lease_1", chunk_id="ch_1", parked_at=t0)
    store.record_pause_park_resume(lease_id="lease_1", resumed_at=t1)
    store.record_pause_park(lease_id="lease_1", chunk_id="ch_1", parked_at=t2)

    assert store.pause_parked_lease_ids() == {"lease_1"}


def test_same_instant_resume_wins_over_its_pause(tmp_path: Path):
    store = _store(tmp_path)
    store.record_pause_park(lease_id="lease_1", chunk_id="ch_1", parked_at=_NOW)
    store.record_pause_park_resume(lease_id="lease_1", resumed_at=_NOW)

    assert store.pause_parked_lease_ids() == set()


def test_a_resume_closes_only_its_own_leases_pause_park(tmp_path: Path):
    """The ``lease_id`` correlation in ``OPEN_PAUSE_PARK`` is load-bearing — without
    it, resuming one chunk would silently un-pause every paused chunk on the runner."""
    store = _store(tmp_path)
    store.record_pause_park(lease_id="lease_1", chunk_id="ch_1", parked_at=_NOW)
    store.record_pause_park(lease_id="lease_2", chunk_id="ch_2", parked_at=_NOW)

    store.record_pause_park_resume(lease_id="lease_1", resumed_at=_NOW + timedelta(minutes=1))

    assert store.pause_parked_lease_ids() == {"lease_2"}


def test_pause_park_resumed_lease_is_not_parked(tmp_path: Path):
    store = _store(tmp_path)
    later = _NOW + timedelta(minutes=5)
    store.record_pause_park(lease_id="lease_1", chunk_id="ch_1", parked_at=_NOW)
    store.record_pause_park_resume(lease_id="lease_1", resumed_at=later)

    assert store.pause_parked_lease_ids() == set()


def _close_lease(store: SqlAlchemyRunnerStore, lease_id: str, chunk_id: str = "ch_1"):
    store.record_closure(lease_id=lease_id, chunk_id=chunk_id, node_id="nd_build", reason="terminal", closed_at=_NOW)


def test_a_park_on_a_closed_lease_is_not_open(tmp_path: Path):
    """A hub-terminal chunk closes its lease with the park never resumed — the closure
    closes the park, across every read that hands the park out."""
    store = _store(tmp_path)
    store.record_pause_park(lease_id="lease_1", chunk_id="ch_1", parked_at=_NOW)
    assert store.pause_parked_lease_ids() == {"lease_1"}

    _close_lease(store, "lease_1")

    assert store.open_pause_parks() == {}
    assert store.pause_parked_lease_ids() == set()
    assert store.parked_lease_ids() == set()


def test_an_ask_park_on_a_closed_lease_is_not_open(tmp_path: Path):
    """A hub-terminal chunk closes its lease with the ask park never resumed — the closure closes the ask park
    across every read that hands it out."""
    store = _store(tmp_path)
    _seed_spawned_lease(store)
    record_ask_in_unit(
        store, lease_id="lease_1", chunk_id="ch_1", question_id="q_1", question="?", options=[], asked_at=_NOW
    )
    store.record_park(lease_id="lease_1", chunk_id="ch_1", question_id="q_1", parked_at=_NOW)
    assert store.ask_parked_lease_ids() == {"lease_1"}
    assert store.open_park("lease_1") is not None

    _close_lease(store, "lease_1")

    assert store.ask_parked_lease_ids() == set()
    assert store.parked_lease_ids() == set()
    assert store.open_park("lease_1") is None


def test_a_later_lease_on_the_same_chunk_parking_afresh_is_open(tmp_path: Path):
    store = _store(tmp_path)
    store.record_pause_park(lease_id="lease_1", chunk_id="ch_1", parked_at=_NOW)
    _close_lease(store, "lease_1")

    store.record_pause_park(lease_id="lease_2", chunk_id="ch_1", parked_at=_NOW + timedelta(minutes=1))

    assert set(store.open_pause_parks()) == {"lease_2"}
    assert store.parked_lease_ids() == {"lease_2"}


def test_parked_lease_ids_is_the_union_of_ask_and_pause_parks(tmp_path: Path):
    store = _store(tmp_path)

    # An ask-park alone (lease_2), a pause-park alone (lease_3), and both on one
    # lease (lease_4) — parked_lease_ids() must read every one of them as parked.
    store.record_park(lease_id="lease_2", chunk_id="ch_2", question_id="qn_1", parked_at=_NOW)
    store.record_pause_park(lease_id="lease_3", chunk_id="ch_3", parked_at=_NOW)
    store.record_park(lease_id="lease_4", chunk_id="ch_4", question_id="qn_2", parked_at=_NOW)
    store.record_pause_park(lease_id="lease_4", chunk_id="ch_4", parked_at=_NOW)

    assert store.ask_parked_lease_ids() == {"lease_2", "lease_4"}
    assert store.pause_parked_lease_ids() == {"lease_3", "lease_4"}
    assert store.parked_lease_ids() == {"lease_2", "lease_3", "lease_4"}


# --- Zero-diff inheritance: parked_lease_ids()'s union covers pause-parks too ---


def test_reap_skips_a_pause_parked_lease_though_pid_reads_alive_and_stale(tmp_path: Path):
    """REAP's skip inherits pause-parks via the union — without it, REAP would kill
    the worker and burn a retry on a chunk the operator merely paused."""
    store = _store(tmp_path)
    _seed_spawned_lease(store)
    store.record_pause_park(lease_id="lease_1", chunk_id="ch_1", parked_at=_NOW)

    later = _NOW + HUNG_AFTER + timedelta(hours=1)
    probe = FakeProbe(alive={(_HANDLE_PID, _HANDLE_START)})
    ctx = _ctx(store, probe=probe, clock=FixedClock(later))

    Reap(ctx).run()

    assert store.active_lease("lease_1") is not None  # claim kept — not closed
    assert probe.killed == []  # worker not killed
    assert [f for f in store.pending_outbound() if f.kind == "escalation.recorded"] == []


def test_mark_resume_intents_skips_a_pause_parked_lease(tmp_path: Path):
    """The graceful-restart marker inherits the skip — a pause-parked lease has no
    live worker to resume, so a graceful shutdown must not mark it."""
    store = _store(tmp_path)
    _seed_spawned_lease(store)
    assert ResumeIntents(make_stores(store)).mark_graceful(now=_NOW) == 1  # unparked: marked
    store.record_resume_clear(lease_id="lease_1", cleared_at=_NOW + timedelta(seconds=1))

    store.record_pause_park(lease_id="lease_1", chunk_id="ch_1", parked_at=_NOW + timedelta(seconds=2))

    assert ResumeIntents(make_stores(store)).mark_graceful(now=_NOW + timedelta(seconds=3)) == 0


def test_mark_crash_resume_intents_skips_a_pause_parked_lease(tmp_path: Path):
    """The crash-recovery marker inherits the skip — after a ``kill -9`` the startup
    scan must not re-detect a pause-parked lease as a crash to resume."""
    store = _store(tmp_path)
    _seed_spawned_lease(store)
    store.record_daemon_liveness(alive_at=_NOW)
    probe = FakeProbe()  # the worker's process is gone — a crash to resume
    later = _NOW + timedelta(seconds=1)

    assert (
        ResumeIntents(make_stores(store)).mark_crashed(liveness=store, process=probe, now=later, stale_after=HUNG_AFTER)
        == 1
    )  # unparked: marked
    store.record_resume_clear(lease_id="lease_1", cleared_at=later)

    store.record_pause_park(lease_id="lease_1", chunk_id="ch_1", parked_at=later)

    assert (
        ResumeIntents(make_stores(store)).mark_crashed(
            liveness=store, process=probe, now=_NOW + timedelta(seconds=2), stale_after=HUNG_AFTER
        )
        == 0
    )


def test_open_pause_parks_carries_each_parks_teardown_facts(tmp_path: Path):
    """The plural ADVANCE hoists once per tick: every open park by lease id,
    each with its ``parked_at`` and the elicitation its interrupt named — ``None`` on a
    park that named none, and absent once resumed."""
    store = _store(tmp_path)
    store.record_pause_park(lease_id="lease_1", chunk_id="ch_1", parked_at=_NOW, interrupted_elicitation_id=7)
    store.record_pause_park(lease_id="lease_2", chunk_id="ch_2", parked_at=_NOW)
    store.record_pause_park(lease_id="lease_3", chunk_id="ch_3", parked_at=_NOW, interrupted_elicitation_id=9)
    store.record_pause_park_resume(lease_id="lease_3", resumed_at=_NOW + timedelta(seconds=1))

    parks = store.open_pause_parks()

    assert set(parks) == {"lease_1", "lease_2"} == store.pause_parked_lease_ids()
    assert (parks["lease_1"].chunk_id, parks["lease_1"].parked_at) == ("ch_1", _NOW)
    assert parks["lease_1"].interrupted_elicitation_id == 7
    assert parks["lease_2"].interrupted_elicitation_id is None
    assert (parks["lease_1"].lease_id, parks["lease_2"].lease_id) == ("lease_1", "lease_2")


def test_open_pause_parks_reads_a_re_parked_leases_newest_park(tmp_path: Path):
    """A crash between the interrupt and the park re-runs the park; the deadline counts
    from the newest durable ``parked_at``, and the newest park's own named elicitation."""
    store = _store(tmp_path)
    store.record_pause_park(lease_id="lease_1", chunk_id="ch_1", parked_at=_NOW, interrupted_elicitation_id=7)
    later = _NOW + timedelta(seconds=30)
    store.record_pause_park(lease_id="lease_1", chunk_id="ch_1", parked_at=later, interrupted_elicitation_id=None)

    park = store.open_pause_parks()["lease_1"]

    assert park.parked_at == later
    assert park.interrupted_elicitation_id is None


def test_open_pause_parks_reads_one_row_per_lease_whatever_the_repark_depth(tmp_path: Path):
    from tests.support.scaffolding import count_rows_read

    def parks_at(depth: int, path: Path):
        path.mkdir()
        store = _store(path)
        for lease in ("lease_a", "lease_b"):
            for n in range(depth):
                # Each re-park is left open beneath the next — only the newest may be read.
                store.record_pause_park(lease_id=lease, chunk_id="ch_" + lease, parked_at=_NOW + timedelta(minutes=n))
        rows = count_rows_read(store.engine, store.open_pause_parks)
        return rows, {k: v.parked_at for k, v in store.open_pause_parks().items()}

    shallow_rows, shallow = parks_at(2, tmp_path / "shallow")
    deep_rows, deep = parks_at(8, tmp_path / "deep")

    assert set(shallow) == set(deep) == {"lease_a", "lease_b"}
    assert shallow_rows == deep_rows == 2
    assert deep == {"lease_a": _NOW + timedelta(minutes=7), "lease_b": _NOW + timedelta(minutes=7)}


def test_open_pause_parks_reads_each_parks_cause(tmp_path: Path):
    """A usage-limited park names its cause; a re-park's newest park names its own; a park recorded without one has none."""
    store = _store(tmp_path)
    store.record_pause_park(lease_id="lease_1", chunk_id="ch_1", parked_at=_NOW, cause="usage-limit")
    store.record_pause_park(lease_id="lease_2", chunk_id="ch_2", parked_at=_NOW)
    store.record_pause_park(lease_id="lease_2", chunk_id="ch_2", parked_at=_NOW + timedelta(seconds=1), cause="x")
    store.record_pause_park(lease_id="lease_3", chunk_id="ch_3", parked_at=_NOW)

    parks = store.open_pause_parks()

    assert (parks["lease_1"].cause, parks["lease_2"].cause) == ("usage-limit", "x")
    assert parks["lease_3"].cause is None
