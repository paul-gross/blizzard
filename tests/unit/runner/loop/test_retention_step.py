"""``Retention`` — the tick's append-only-lane pruner.

Each of outbound/heartbeat/external-usage-sample retention is its own store-level
derivation, already proven against a real store in ``tests/component/runner/store/test_store.py``. This
file pins only the step's own contract over that: it calls every lane once per floor, and one
lane's prune raising never costs the others theirs. The worker-stdout lane is
filesystem- rather than store-backed, so its own age-based sweep is proven directly here
too, rather than in ``tests/component/runner/store/test_store.py``.
"""

from __future__ import annotations

import dataclasses
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import sqlalchemy as sa

from tests.support.runner_fakes import (
    FIXTURE_RUNNER_ID,
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    SqlAlchemyRunnerStore,
    make_context,
    make_store,
    serving,
)
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.loop.context import LoopConfig, LoopContext
from winter_fleet.runner.loop.retention_floor import RETENTION_FLOOR, RetentionPasses
from winter_fleet.runner.loop.steps import Retention
from winter_fleet.runner.store.schema import (
    external_usage_samples,
    heartbeats,
    runner_floor_clears,
    runner_usage_limits,
    subscription_floor_clears,
    subscription_usage_limits,
)
from winter_fleet.runner.throttle.usage_limits import FloorClear, UsageLimitMark

_NOW = datetime(2026, 9, 13, 12, 0, 0, tzinfo=UTC)
_HANDLE = WorkerHandle(session_id="sess-1", pid=100, process_start_time="start-100", pgid=100)


class _RaisingOnCall:
    """Wraps a real store, raising when one named method is called — every other
    attribute (including every other method) passes straight through to ``inner``. Lets a
    test isolate exactly one lane's prune failure without faking the other two."""

    def __init__(self, inner: object, method: str) -> None:
        self._inner = inner
        self._method = method

    def __getattr__(self, name: str) -> object:
        if name == self._method:

            def _raise(*args: object, **kwargs: object) -> object:
                raise RuntimeError(f"{name} failed (scripted)")

            return _raise
        return getattr(self._inner, name)


def _store(tmp_path: Path):
    return make_store(f"sqlite:///{tmp_path / 'runner.db'}")


def _ctx(store: SqlAlchemyRunnerStore, *, config: LoopConfig | None = None):
    return make_context(
        store,
        hub=FakeHub(),
        provider=FakeProvider({}),
        harness=FakeHarness(handle=_HANDLE, verdict=None),
        probe=FakeProbe(),
        clock=FixedClock(_NOW),
        config=config or LoopConfig(runner_name="r1", runner_id=FIXTURE_RUNNER_ID, bindings=serving(), agents=1),
    )


def _seed_a_stale_and_a_pending_outbound_fact(store: SqlAlchemyRunnerStore, *, old: datetime) -> int:
    """A pending row (the floor) plus an acked, aged one below it — the ordinary
    prunable case (mirrors ``tests/component/runner/store/test_store.py``'s own outbound retention tests)."""
    stale = store.enqueue_outbound(kind="lease.minted", chunk_id="ch_1", lease_id="l", payload="{}", created_at=old)
    store.enqueue_outbound(kind="lease.minted", chunk_id="ch_1", lease_id="l", payload="{}", created_at=old)
    store.ack_outbound(stale, acked_at=old)
    return stale


def _seed_a_superseded_and_a_newest_heartbeat(store: SqlAlchemyRunnerStore, *, old: datetime) -> None:
    store.record_heartbeat(lease_id="lease_1", beat_at=old)
    store.record_heartbeat(lease_id="lease_1", beat_at=old + timedelta(minutes=1))


def _seed_a_superseded_and_a_newest_usage_sample(store: SqlAlchemyRunnerStore, *, old: datetime) -> None:
    store.record_external_usage_attempt(
        slug="anthropic", sampled_at=old, payload=None, report_kind="", report_payload=""
    )
    store.record_external_usage_attempt(
        slug="anthropic", sampled_at=old + timedelta(minutes=1), payload=None, report_kind="", report_payload=""
    )


def _seed_superseded_and_newest_floor_facts(ctx: LoopContext, *, old: datetime) -> None:
    """An aged mark and clear per key, each superseded by a newer one that is itself aged past the window."""
    for generation, at in ((1, old), (2, old + timedelta(minutes=1))):
        mark = UsageLimitMark(
            marked_at=at,
            resets_at=None,
            window=None,
            window_resets_at=None,
            harness_id="claude-code",
            detail="limit reached",
            lease_id="lease_1",
            epoch=1,
            generation=generation,
            invocation_kind="worker",
        )
        ctx.host_stores.usage_limits.record_usage_limit_mark("anthropic", mark)
        ctx.host_stores.usage_limits.record_floor_clear("anthropic", FloorClear(cleared_at=at, by="operator"))
        ctx.stores.usage_limits.record_usage_limit_mark(mark)
        ctx.stores.usage_limits.record_floor_clear(FloorClear(cleared_at=at, by="operator"))


def _floor_fact_row_counts(store: SqlAlchemyRunnerStore) -> list[int]:
    keyed = (
        (subscription_usage_limits, subscription_usage_limits.c.slug == "anthropic"),
        (subscription_floor_clears, subscription_floor_clears.c.slug == "anthropic"),
        (runner_usage_limits, runner_usage_limits.c.runner_id == FIXTURE_RUNNER_ID),
        (runner_floor_clears, runner_floor_clears.c.runner_id == FIXTURE_RUNNER_ID),
    )
    with store.engine.connect() as conn:
        return [int(conn.execute(sa.select(sa.func.count()).select_from(t).where(k)).scalar_one()) for t, k in keyed]


def _heartbeat_row_count(store: SqlAlchemyRunnerStore) -> int:
    with store.engine.connect() as conn:
        return int(
            conn.execute(
                sa.select(sa.func.count())
                .select_from(heartbeats)
                .where(heartbeats.c.lease_id == "lease_1", heartbeats.c.runner_id == FIXTURE_RUNNER_ID)
            ).scalar_one()
        )


def _usage_sample_row_count(store: SqlAlchemyRunnerStore) -> int:
    with store.engine.connect() as conn:
        return int(
            conn.execute(
                sa.select(sa.func.count())
                .select_from(external_usage_samples)
                .where(external_usage_samples.c.slug == "anthropic")
            ).scalar_one()
        )


def test_retention_prunes_every_lane_on_its_first_pass(tmp_path: Path) -> None:
    store = _store(tmp_path)
    old = _NOW - timedelta(days=8)  # past every lane's own retention window
    stale_outbound_seq = _seed_a_stale_and_a_pending_outbound_fact(store, old=old)
    _seed_a_superseded_and_a_newest_heartbeat(store, old=old)
    _seed_a_superseded_and_a_newest_usage_sample(store, old=old)
    ctx = _ctx(store)
    _seed_superseded_and_newest_floor_facts(ctx, old=_NOW - timedelta(days=9))

    Retention(ctx).run()

    assert stale_outbound_seq not in {f.seq for f in store.recent_outbound(10)}
    assert _heartbeat_row_count(store) == 1
    assert _usage_sample_row_count(store) == 1
    assert _floor_fact_row_counts(store) == [1, 1, 1, 1]


def test_one_lanes_prune_failure_does_not_cost_the_others_theirs(tmp_path: Path) -> None:
    """A diagnostic-adjacent lane must never be able to end the sweep it rides in. The
    liveness store raises on ``prune_heartbeats``; the assertion that matters is the OTHER
    two lanes' prunes still landing, which a total-abort implementation would not satisfy."""
    store = _store(tmp_path)
    old = _NOW - timedelta(days=8)
    stale_outbound_seq = _seed_a_stale_and_a_pending_outbound_fact(store, old=old)
    _seed_a_superseded_and_a_newest_heartbeat(store, old=old)
    _seed_a_superseded_and_a_newest_usage_sample(store, old=old)
    ctx = _ctx(store)
    failing_liveness = _RaisingOnCall(ctx.stores.liveness, "prune_heartbeats")
    ctx = dataclasses.replace(ctx, stores=dataclasses.replace(ctx.stores, liveness=failing_liveness))

    Retention(ctx).run()  # must not raise

    assert stale_outbound_seq not in {f.seq for f in store.recent_outbound(10)}  # outbound still pruned
    assert _usage_sample_row_count(store) == 1  # usage still pruned
    assert _heartbeat_row_count(store) == 2  # the raising lane's own prune never landed


def test_retention_sweeps_worker_stdout_and_stderr_past_the_retention_window(tmp_path: Path) -> None:
    """Both streams, past a configured retention window, are pruned; anything inside the
    window — including a still-fresh file from an unrelated lease/generation — is left."""
    store = _store(tmp_path)
    stdout_dir = tmp_path / "worker-stdout"
    stdout_dir.mkdir()
    old_stdout = stdout_dir / "lease_a.1.stdout"
    old_stderr = stdout_dir / "lease_a.1.stderr"
    fresh_stdout = stdout_dir / "lease_b.1.stdout"
    for f in (old_stdout, old_stderr, fresh_stdout):
        f.write_text("envelope")
    stale_mtime = (_NOW - timedelta(days=15)).timestamp()  # past the 14-day default
    os.utime(old_stdout, (stale_mtime, stale_mtime))
    os.utime(old_stderr, (stale_mtime, stale_mtime))
    config = LoopConfig(
        runner_name="r1",
        runner_id=FIXTURE_RUNNER_ID,
        bindings=serving(),
        agents=1,
        worker_stdout_dir=str(stdout_dir),
    )
    ctx = _ctx(store, config=config)

    Retention(ctx).run()

    assert not old_stdout.exists()
    assert not old_stderr.exists()
    assert fresh_stdout.exists()


def test_worker_stdout_sweep_failure_does_not_cost_the_others_theirs(tmp_path: Path) -> None:
    store = _store(tmp_path)
    old = _NOW - timedelta(days=8)
    stale_outbound_seq = _seed_a_stale_and_a_pending_outbound_fact(store, old=old)
    _seed_a_superseded_and_a_newest_heartbeat(store, old=old)
    _seed_a_superseded_and_a_newest_usage_sample(store, old=old)
    ctx = _ctx(store)
    failing_worker_files = _RaisingOnCall(ctx.worker_files, "sweep")
    ctx = dataclasses.replace(ctx, worker_files=failing_worker_files)

    Retention(ctx).run()  # must not raise

    assert stale_outbound_seq not in {f.seq for f in store.recent_outbound(10)}  # outbound still pruned
    assert _heartbeat_row_count(store) == 1  # heartbeat still pruned
    assert _usage_sample_row_count(store) == 1  # usage still pruned


class _CountingLanes:
    """Every lane's prune, counted — ``ctx`` rebuilt over stores and files that record a call."""

    def __init__(self, ctx: LoopContext) -> None:
        self.calls: list[str] = []
        outer = self

        class _Counting:
            def __init__(self, inner: object, lane: str, method: str) -> None:
                self._inner, self._lane, self._method = inner, lane, method

            def __getattr__(self, name: str) -> object:
                if name == self._method:

                    def _count(*args: object, **kwargs: object) -> int:
                        outer.calls.append(self._lane)
                        return 0

                    return _count
                return getattr(self._inner, name)

        stores = ctx.stores
        stores = dataclasses.replace(stores, outbound=_Counting(stores.outbound, "outbound", "prune_outbound"))
        stores = dataclasses.replace(stores, liveness=_Counting(stores.liveness, "heartbeat", "prune_heartbeats"))
        stores = dataclasses.replace(
            stores, usage_limits=_Counting(stores.usage_limits, "runner floor", "prune_usage_limits")
        )
        host_stores = dataclasses.replace(
            ctx.host_stores,
            external_usage=_Counting(ctx.host_stores.external_usage, "usage", "prune_external_usage_samples"),
            usage_limits=_Counting(ctx.host_stores.usage_limits, "subscription floor", "prune_usage_limits"),
        )
        self.ctx = dataclasses.replace(
            ctx,
            stores=stores,
            host_stores=host_stores,
            worker_files=_Counting(ctx.worker_files, "stdout", "sweep"),
            retention_passes=RetentionPasses(),
        )


_ALL_LANES = ["outbound", "heartbeat", "usage", "subscription floor", "runner floor", "stdout"]


def test_a_pass_inside_the_floor_calls_no_lane_and_one_past_it_calls_every_lane(tmp_path: Path) -> None:
    counting = _CountingLanes(_ctx(_store(tmp_path)))
    clock = FixedClock(_NOW)
    ctx = dataclasses.replace(counting.ctx, clock=clock)

    Retention(ctx).run()
    assert counting.calls == _ALL_LANES  # the first pass prunes every lane

    counting.calls.clear()
    clock.advance(RETENTION_FLOOR - timedelta(seconds=1))
    Retention(ctx).run()
    assert counting.calls == []  # inside the floor

    clock.advance(timedelta(seconds=1))
    Retention(ctx).run()
    assert counting.calls == _ALL_LANES  # the floor has elapsed


def test_a_pass_with_a_failed_lane_still_starts_the_floor(tmp_path: Path) -> None:
    store = _store(tmp_path)
    ctx = _ctx(store)
    failing = _RaisingOnCall(ctx.stores.liveness, "prune_heartbeats")
    ctx = dataclasses.replace(
        ctx, stores=dataclasses.replace(ctx.stores, liveness=failing), retention_passes=RetentionPasses()
    )

    Retention(ctx).run()

    assert ctx.retention_passes is not None
    assert not ctx.retention_passes.due(_NOW)


def test_each_store_lane_prunes_past_the_window_its_config_names(tmp_path: Path) -> None:
    """Each window reaches its own lane from ``ctx.config``: no two share a value, so a crossed wire shows."""
    seen: dict[str, timedelta] = {}

    class _Window:
        def __init__(self, inner: object, lane: str, method: str) -> None:
            self._inner, self._lane, self._method = inner, lane, method

        def __getattr__(self, name: str) -> object:
            if name == self._method:

                def _record(*, now: datetime, retention: timedelta) -> int:
                    seen[self._lane] = retention
                    return 0

                return _record
            return getattr(self._inner, name)

    config = LoopConfig(
        runner_name="r1",
        runner_id=FIXTURE_RUNNER_ID,
        bindings=serving(),
        agents=1,
        outbound_retention_days=2,
        heartbeat_retention_days=3,
        execution_observation_retention_days=4,
        usage_sample_retention_days=5,
        credential_renewal_retention_days=6,
    )
    ctx = _ctx(_store(tmp_path), config=config)
    stores = dataclasses.replace(
        ctx.stores,
        outbound=_Window(ctx.stores.outbound, "outbound", "prune_outbound"),
        liveness=_Window(ctx.stores.liveness, "heartbeat", "prune_heartbeats"),
        execution_observations=_Window(
            ctx.stores.execution_observations, "observation", "prune_execution_observations"
        ),
    )
    usage = _Window(ctx.host_stores.external_usage, "usage", "prune_external_usage_samples")
    renewals = _Window(usage, "renewal", "prune_credential_renewals")
    host_stores = dataclasses.replace(ctx.host_stores, external_usage=renewals)

    Retention(dataclasses.replace(ctx, stores=stores, host_stores=host_stores)).run()

    assert seen == {
        "outbound": timedelta(days=2),
        "heartbeat": timedelta(days=3),
        "observation": timedelta(days=4),
        "usage": timedelta(days=5),
        "renewal": timedelta(days=6),
    }
