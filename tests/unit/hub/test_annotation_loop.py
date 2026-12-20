"""Unit tests for the hub's sweep-loop background driver (``Sweep``), shared by every timed sweep,
and for ``lifespan``'s task-starting conditions.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import structlog
from fastapi import FastAPI
from structlog.testing import capture_logs

from tests.support.config_inputs import load_hub_config
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.platform_tracing.handle import DisabledPlatformTracing
from winter_fleet.hub.app import Sweep, lifespan
from winter_fleet.hub.config import HubConfig
from winter_fleet.hub.delivery.action_loop import ActionLoop
from winter_fleet.hub.domain.sweeps.locks import SweepLocks
from winter_fleet.hub.domain.sweeps.names import SweepMode, SweepModes, SweepName
from winter_fleet.hub.domain.sweeps.roster import ISweepsEveryTenant, SweepRoster
from winter_fleet.hub.settings.service import HubSettingsAuthoring
from winter_fleet.hub.settings.source import HubConfigSource
from winter_fleet.hub.store.errors import HubStoreErrorFactory


class _CountingReconciler:
    """A fake reconciler — counts ``sweep()`` calls, optionally raising on named ones."""

    def __init__(self, *, fail_on: set[int] | None = None) -> None:
        self.calls = 0
        self._fail_on = fail_on or set()

    def sweep(self) -> None:
        self.calls += 1
        if self.calls in self._fail_on:
            raise RuntimeError("boom")


async def test_settings_read_failure_retries_without_running_a_pass(tmp_path: Path) -> None:
    shutdown = asyncio.Event()
    loop = asyncio.get_running_loop()
    reads = 0
    calls = 0

    def config() -> HubConfig:
        nonlocal reads
        reads += 1
        if reads == 1:
            raise RuntimeError("store unavailable")
        return HubConfig(root=tmp_path, db_url="sqlite:///:memory:")

    def reconcile() -> None:
        nonlocal calls
        calls += 1
        loop.call_soon_threadsafe(shutdown.set)

    with capture_logs() as logs:
        await asyncio.wait_for(Sweep(SweepName.CLOSE_DRAIN, reconcile, 86400, shutdown, pass_config=config).run(), 3)
    assert reads == 2
    assert calls == 1
    assert any(entry["event"] == "sweep settings read failed" for entry in logs)


async def test_failed_boot_read_wakes_on_interval_change(tmp_path: Path) -> None:
    shutdown = asyncio.Event()
    failed = asyncio.Event()
    passed = asyncio.Event()
    loop = asyncio.get_running_loop()
    listener: Callable[[frozenset[str]], None] | None = None
    reads = 0
    recovered = False

    def subscribe(callback: Callable[[frozenset[str]], None]) -> Callable[[], None]:
        nonlocal listener
        listener = callback
        return lambda: None

    def config() -> HubConfig:
        nonlocal reads
        reads += 1
        if not recovered:
            failed.set()
            raise HubStoreErrorFactory(structlog.get_logger()).from_driver(RuntimeError("offline"), operation="read")
        return HubConfig(root=tmp_path, db_url="sqlite:///:memory:")

    def reconcile() -> None:
        loop.call_soon_threadsafe(passed.set)

    sweep = Sweep(
        SweepName.FORGE_STATUS,
        reconcile,
        5,
        shutdown,
        pass_config=config,
        live_interval=lambda: 5,
        subscribe=subscribe,
        interval_key="annotation_interval_seconds",
    )
    with capture_logs() as logs:
        task = asyncio.create_task(sweep.run())
        try:
            await asyncio.wait_for(failed.wait(), 1)
            await asyncio.sleep(0.05)
            assert reads == 1
            recovered = True
            assert listener is not None
            listener(frozenset({"annotation_interval_seconds"}))
            await asyncio.wait_for(passed.wait(), 1)
            assert reads == 2
        finally:
            shutdown.set()
            await asyncio.wait_for(task, 1)
    assert sum("hub store read failed" in entry["event"] for entry in logs) == 1
    assert not any(entry["event"] == "sweep settings read failed" for entry in logs)


async def test_notification_during_retry_cleanup_is_not_lost(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    shutdown = asyncio.Event()
    failed = asyncio.Event()
    passed = asyncio.Event()
    loop = asyncio.get_running_loop()
    listener: Callable[[frozenset[str]], None] | None = None
    reads = 0
    gather = asyncio.gather
    injected = False

    def subscribe(callback: Callable[[frozenset[str]], None]) -> Callable[[], None]:
        nonlocal listener
        listener = callback
        return lambda: None

    async def notify_during_cleanup(*args: Any, **kwargs: Any) -> Any:
        nonlocal injected
        if not injected:
            injected = True
            assert listener is not None
            listener(frozenset({"annotation_interval_seconds"}))
        return await gather(*args, **kwargs)

    def config() -> HubConfig:
        nonlocal reads
        reads += 1
        if reads <= 2:
            failed.set()
            raise RuntimeError("offline")
        return HubConfig(root=tmp_path, db_url="sqlite:///:memory:")

    def reconcile() -> None:
        loop.call_soon_threadsafe(passed.set)

    sweep = Sweep(
        SweepName.FORGE_STATUS,
        reconcile,
        5,
        shutdown,
        pass_config=config,
        live_interval=lambda: 5,
        subscribe=subscribe,
        interval_key="annotation_interval_seconds",
    )
    monkeypatch.setattr(asyncio, "gather", notify_during_cleanup)
    task = asyncio.create_task(sweep.run())
    try:
        await asyncio.wait_for(failed.wait(), 1)
        assert listener is not None
        listener(frozenset({"annotation_interval_seconds"}))
        await asyncio.wait_for(passed.wait(), 1)
        assert reads == 3
    finally:
        shutdown.set()
        await asyncio.wait_for(task, 1)


async def test_wake_settings_read_failure_retries_without_another_change() -> None:
    shutdown = asyncio.Event()
    loop = asyncio.get_running_loop()
    first_pass = asyncio.Event()
    failed_read = asyncio.Event()
    listener: Callable[[frozenset[str]], None] | None = None
    reads = 0
    calls = 0

    def subscribe(callback: Callable[[frozenset[str]], None]) -> Callable[[], None]:
        nonlocal listener
        listener = callback
        return lambda: None

    def interval() -> int:
        nonlocal reads
        reads += 1
        if reads == 2:
            failed_read.set()
            raise HubStoreErrorFactory(structlog.get_logger()).from_driver(RuntimeError("offline"), operation="read")
        return 0 if reads >= 3 else 3600

    def reconcile() -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            loop.call_soon_threadsafe(first_pass.set)
        else:
            loop.call_soon_threadsafe(shutdown.set)

    sweep = Sweep(
        SweepName.FORGE_STATUS,
        reconcile,
        3600,
        shutdown,
        live_interval=interval,
        subscribe=subscribe,
        interval_key="annotation_interval_seconds",
    )
    with capture_logs() as logs:
        task = asyncio.create_task(sweep.run())
        try:
            await asyncio.wait_for(first_pass.wait(), 2)
            assert listener is not None
            listener(frozenset({"annotation_interval_seconds"}))
            await asyncio.wait_for(failed_read.wait(), 2)
            assert not task.done()
            await asyncio.wait_for(task, 3)
            assert calls == 2
            assert reads >= 3
        finally:
            shutdown.set()
            await task
    assert sum("hub store read failed" in entry["event"] for entry in logs) == 1
    assert not any(entry["event"] == "sweep settings read failed" for entry in logs)


async def test_loop_calls_sweep_once_per_interval_with_no_real_sleeping() -> None:
    reconciler = _CountingReconciler()
    shutdown = asyncio.Event()

    async def _stop_once_three_sweeps_land() -> None:
        while reconciler.calls < 3:
            await asyncio.sleep(0)
        shutdown.set()

    await asyncio.wait_for(
        asyncio.gather(
            Sweep(SweepName.CLOSE_DRAIN, reconciler.sweep, 0, shutdown).run(), _stop_once_three_sweeps_land()
        ),
        timeout=2.0,
    )

    assert reconciler.calls >= 3


async def test_loop_survives_a_sweep_that_raises() -> None:
    """A bad tick is logged and swallowed by the roster's pass — it must not kill the loop."""
    reconciler = _CountingReconciler(fail_on={1})
    shutdown = asyncio.Event()
    roster = _roster({SweepName.CLOSE_DRAIN: reconciler})

    async def _stop_once_two_sweeps_land() -> None:
        while reconciler.calls < 2:
            await asyncio.sleep(0)
        shutdown.set()

    await asyncio.wait_for(
        asyncio.gather(
            Sweep(SweepName.CLOSE_DRAIN, lambda: roster.pass_every_tenant(SweepName.CLOSE_DRAIN), 0, shutdown).run(),
            _stop_once_two_sweeps_land(),
        ),
        timeout=2.0,
    )

    assert reconciler.calls >= 2


async def test_loop_returns_promptly_when_shutdown_fires_mid_wait() -> None:
    """A long interval, but the loop returns almost immediately once ``shutdown`` fires
    concurrently — the wait races the event rather than holding a drain."""
    reconciler = _CountingReconciler()
    shutdown = asyncio.Event()

    task = asyncio.ensure_future(Sweep(SweepName.CLOSE_DRAIN, reconciler.sweep, 3600, shutdown).run())
    await asyncio.sleep(0.05)  # let the loop run its first sweep and enter the interval wait
    assert reconciler.calls == 1

    shutdown.set()
    await asyncio.wait_for(task, timeout=1.0)


# --------------------------------------------------------------------------- #
# lifespan's task-starting conditions


def _roster(every_tenant: dict[SweepName, ISweepsEveryTenant]) -> SweepRoster:
    return SweepRoster(
        every_tenant=every_tenant, one_tenant={}, locks=SweepLocks(), clock=FixedClock(datetime(2026, 1, 1, tzinfo=UTC))
    )


class _FakeWorkSources:
    """A minimal stand-in for ``IWorkSourceRegistry`` — only ``annotating_ids()``,
    the one method ``Sweep.all`` still consults to decide whether to start a loop."""

    def __init__(self, *, annotating: tuple[str, ...] = ()) -> None:
        self._annotating = annotating

    def annotating_ids(self) -> list[str]:
        return list(self._annotating)


class _FakeProcess:
    """A minimal stand-in for the hub's process — only what ``lifespan`` resolves through ``process.resolver``: the
    sweep roster over ``annotation`` when given, ``close_drain``, ``event_derivation`` and ``tenant_teardown_sweep``,
    with no export; the action loop started and stopped around the sweeps; and ``process.tenants``, closed first."""

    def __init__(
        self,
        *,
        work_sources: _FakeWorkSources,
        close_drain: _CountingReconciler | None = None,
        event_derivation: _CountingReconciler | None = None,
        annotation: _CountingReconciler | None = None,
    ) -> None:
        self.work_sources = work_sources
        self.config: HubConfig
        self.close_drain = close_drain or _CountingReconciler()
        self.event_derivation = event_derivation or _CountingReconciler()
        self.tenant_teardown_sweep = _CountingReconciler()
        self.cadence = _CountingReconciler()
        self.annotation = annotation
        self.action_loop = ActionLoop()
        # The process ``lifespan`` resolves the action loop from and closes the tenant scopes of.
        self.process = SimpleNamespace(
            tenants=SimpleNamespace(close=lambda: None), resolver=SimpleNamespace(get=self._resolve)
        )

    def _resolve(self, key: object) -> object:
        if key is SweepRoster:
            return self.sweeps
        if key is HubConfig:
            return self.config
        if key is ActionLoop:
            return self.action_loop
        return None

    @property
    def sweeps(self) -> SweepRoster:
        built: dict[SweepName, ISweepsEveryTenant] = {
            SweepName.CADENCE: self.cadence,
            SweepName.EVENT_DERIVATION: self.event_derivation,
            SweepName.CLOSE_DRAIN: self.close_drain,
            SweepName.TENANT_TEARDOWN: self.tenant_teardown_sweep,
        }
        if self.annotation is not None:
            built[SweepName.FORGE_STATUS] = self.annotation
        return _roster(built)


class _FakeApp(FastAPI):
    """A real ``FastAPI`` carrying only the
    ``app.state.{hub_process,shutdown,platform_tracing,flow_driver}`` ``lifespan`` reads, over a fake
    process."""

    def __init__(self, services: _FakeProcess, config: HubConfig) -> None:
        super().__init__()
        self.state.hub_process = services.process
        services.config = config
        self.state.shutdown = asyncio.Event()
        self.state.platform_tracing = DisabledPlatformTracing()
        self.state.flow_driver = None


@pytest.mark.parametrize(
    ("name", "initial"),
    [
        (SweepName.EVENT_DERIVATION, 300),
        (SweepName.CLOSE_DRAIN, 300),
        (SweepName.TENANT_TEARDOWN, 300),
        (SweepName.CADENCE, 300),
        (SweepName.CADENCE, 10**400),
    ],
)
@pytest.mark.usefixtures("no_early_second_pass")
async def test_live_sweep_interval_shortens_a_running_wait(tmp_path: Path, name: SweepName, initial: int) -> None:
    def configured(seconds: int) -> HubConfig:
        (tmp_path / "blizzard-hub.toml").write_text(f"[sweeps.{name}]\ninterval_seconds = {seconds}\n")
        return load_hub_config(tmp_path)

    listeners: list[Callable[[frozenset[str]], None]] = []

    def subscribe(listener: Callable[[frozenset[str]], None]) -> Callable[[], None]:
        listeners.append(listener)
        return listeners.clear

    services = _FakeProcess(work_sources=_FakeWorkSources())
    current = configured(initial)
    app = _FakeApp(services, current)
    resolve = services.process.resolver.get
    read = asyncio.Event()

    def resolved() -> HubConfig:
        read.set()
        return current

    def get(key: object) -> object:
        if key == (HubSettingsAuthoring | None):
            return SimpleNamespace(subscribe=subscribe)
        if key is HubConfigSource:
            return SimpleNamespace(resolved=resolved)
        return resolve(key)

    services.process.resolver.get = get
    sweep = next(s for s in Sweep.all(app) if s.config_name == name)
    assert sweep.interval_seconds == initial
    counter = {
        SweepName.CLOSE_DRAIN: services.close_drain,
        SweepName.EVENT_DERIVATION: services.event_derivation,
        SweepName.TENANT_TEARDOWN: services.tenant_teardown_sweep,
        SweepName.CADENCE: services.cadence,
    }[name]
    task = asyncio.create_task(sweep.run())
    try:
        async with asyncio.timeout(3):
            while counter.calls < 1:
                await asyncio.sleep(0.01)
            # Recompute the live wait from the integer itself, not the initial float jitter.
            read.clear()
            current = configured(initial + 1)
            listeners[0](frozenset({f"sweeps.{name}.interval_seconds"}))
            await read.wait()
            assert counter.calls == 1
            current = configured(1)
            listeners[0](frozenset({f"sweeps.{name}.interval_seconds"}))
            while counter.calls < 2:
                await asyncio.sleep(0.01)
    finally:
        sweep.shutdown.set()
        await asyncio.wait_for(task, 1)


@pytest.fixture
def no_early_second_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin each lifespan sweep's jitter to its whole interval. The jitter is drawn from ``[0, interval)`` and offsets
    the second pass, so a draw inside a test's window would add a pass to a count that expects only the first."""

    def _whole_interval(low: float, high: float) -> float:
        return high

    monkeypatch.setattr("winter_fleet.hub.app.random.uniform", _whole_interval)


@pytest.mark.usefixtures("no_early_second_pass")
async def test_lifespan_starts_the_event_derivation_loop_unconditionally(tmp_path: Path) -> None:
    """No work source opts a chunk's transcript events into anything —
    the sweep is yielded and started regardless."""
    event_derivation = _CountingReconciler()
    services = _FakeProcess(work_sources=_FakeWorkSources())
    services.event_derivation = event_derivation
    app = _FakeApp(services, HubConfig(root=tmp_path, db_url="sqlite:///:memory:"))

    async with lifespan(app):
        await asyncio.sleep(0.05)  # let the loop run its first sweep and enter the interval wait

    assert event_derivation.calls == 1


@pytest.mark.usefixtures("no_early_second_pass")
async def test_lifespan_starts_the_close_drain_loop_unconditionally(tmp_path: Path) -> None:
    """The enqueue is source-agnostic, so the drain runs whether or not
    any source is close-capable today — the sweep is yielded and started regardless,
    like its sibling above."""
    close_drain = _CountingReconciler()
    services = _FakeProcess(work_sources=_FakeWorkSources())
    services.close_drain = close_drain
    app = _FakeApp(services, HubConfig(root=tmp_path, db_url="sqlite:///:memory:"))

    async with lifespan(app):
        await asyncio.sleep(0.05)  # let the loop run its first sweep and enter the interval wait

    assert close_drain.calls == 1


async def test_the_sweep_set_carries_the_injected_annotator_when_one_is_present(tmp_path: Path) -> None:
    annotator = _CountingReconciler()
    services = _FakeProcess(work_sources=_FakeWorkSources(annotating=("widget",)), annotation=annotator)
    app = _FakeApp(services, HubConfig(root=tmp_path, db_url="sqlite:///:memory:"))

    sweeps = list(Sweep.all(app))

    [sweep] = [sweep for sweep in sweeps if sweep.logger_name == "winter_fleet.hub.forge_status"]
    sweep.reconciler()
    assert annotator.calls == 1
    assert sweep.interval_seconds == services.config.annotation_interval_seconds
    assert sweep.shutdown is app.state.shutdown
    assert sweep.jitter_seconds is not None
    assert 0 <= sweep.jitter_seconds < sweep.interval_seconds


async def test_the_sweep_set_has_no_forge_status_sweep_without_an_annotator(tmp_path: Path) -> None:
    services = _FakeProcess(work_sources=_FakeWorkSources())
    app = _FakeApp(services, HubConfig(root=tmp_path, db_url="sqlite:///:memory:"))

    sweeps = list(Sweep.all(app))

    assert all(sweep.logger_name != "winter_fleet.hub.forge_status" for sweep in sweeps)


# --------------------------------------------------------------------------- #
# jitter, elapsed-time logging, and overrun warning


async def test_the_first_pass_runs_immediately_even_with_a_large_jitter() -> None:
    """A freshly booted or crash-recovered process must not wait out a sweep's own
    jitter before its first, convergence-critical pass — only its
    second pass onward is offset."""
    reconciler = _CountingReconciler()
    shutdown = asyncio.Event()

    task = asyncio.ensure_future(
        Sweep(SweepName.CLOSE_DRAIN, reconciler.sweep, 3600, shutdown, jitter_seconds=3600).run()
    )
    await asyncio.sleep(0.05)
    assert reconciler.calls == 1  # the first pass never waits out the jitter

    shutdown.set()
    await asyncio.wait_for(task, timeout=1.0)
    assert reconciler.calls == 1  # shutdown fired before the post-first-pass jitter elapsed


async def test_shutdown_during_the_post_first_pass_jitter_returns_promptly() -> None:
    reconciler = _CountingReconciler()
    shutdown = asyncio.Event()

    task = asyncio.ensure_future(
        Sweep(SweepName.CLOSE_DRAIN, reconciler.sweep, 3600, shutdown, jitter_seconds=3600).run()
    )
    await asyncio.sleep(0.05)  # let the immediate first pass land
    shutdown.set()

    await asyncio.wait_for(task, timeout=1.0)  # returns almost immediately, not after the 3600s jitter


async def test_elapsed_time_is_logged_every_pass() -> None:
    reconciler = _CountingReconciler()
    shutdown = asyncio.Event()
    ticks = iter([100.0, 100.25, 200.0, 200.1])  # (start, end) pairs for two passes

    async def _stop_once_two_sweeps_land() -> None:
        while reconciler.calls < 2:
            await asyncio.sleep(0)
        shutdown.set()

    with capture_logs() as logs:
        await asyncio.wait_for(
            asyncio.gather(
                Sweep(SweepName.CLOSE_DRAIN, reconciler.sweep, 0, shutdown, timer=lambda: next(ticks)).run(),
                _stop_once_two_sweeps_land(),
            ),
            timeout=2.0,
        )

    completed = [entry for entry in logs if entry["event"] == "sweep pass completed"]
    assert len(completed) >= 2
    assert all("elapsed_seconds" in entry for entry in completed)


async def test_a_pass_exceeding_its_interval_logs_a_warning_naming_the_sweep() -> None:
    reconciler = _CountingReconciler()
    shutdown = asyncio.Event()
    ticks = iter([0.0, 10.0])  # a single 10s pass against a 1s interval — an overrun

    async def _stop_once_one_sweep_lands() -> None:
        while reconciler.calls < 1:
            await asyncio.sleep(0)
        shutdown.set()

    with capture_logs() as logs:
        await asyncio.wait_for(
            asyncio.gather(
                Sweep(SweepName.CLOSE_DRAIN, reconciler.sweep, 1, shutdown, timer=lambda: next(ticks)).run(),
                _stop_once_one_sweep_lands(),
            ),
            timeout=2.0,
        )

    warnings = [entry for entry in logs if entry["log_level"] == "warning"]
    assert len(warnings) == 1
    assert warnings[0]["event"] == "sweep pass exceeded its own interval"
    assert warnings[0]["sweep"] == "winter_fleet.hub.work_closure"


async def test_a_pass_within_its_interval_logs_no_overrun_warning() -> None:
    reconciler = _CountingReconciler()
    shutdown = asyncio.Event()
    ticks = iter([0.0, 0.1])  # well inside a 60s interval

    async def _stop_once_one_sweep_lands() -> None:
        while reconciler.calls < 1:
            await asyncio.sleep(0)
        shutdown.set()

    with capture_logs() as logs:
        await asyncio.wait_for(
            asyncio.gather(
                Sweep(SweepName.CLOSE_DRAIN, reconciler.sweep, 60, shutdown, timer=lambda: next(ticks)).run(),
                _stop_once_one_sweep_lands(),
            ),
            timeout=2.0,
        )

    assert not [entry for entry in logs if entry["log_level"] == "warning"]


# --------------------------------------------------------------------------- #
# modes and locks


async def test_the_sweep_set_has_no_sweep_for_a_stepped_one(tmp_path: Path) -> None:
    services = _FakeProcess(work_sources=_FakeWorkSources())
    config = HubConfig(
        root=tmp_path,
        db_url="sqlite:///:memory:",
        sweeps=SweepModes({SweepName.CLOSE_DRAIN: SweepMode.STEPPED, SweepName.EVENT_DERIVATION: SweepMode.TIMED}),
    )

    names = [sweep.config_name for sweep in Sweep.all(_FakeApp(services, config))]

    assert names == [SweepName.EVENT_DERIVATION, SweepName.TENANT_TEARDOWN, SweepName.CADENCE]


@pytest.mark.usefixtures("no_early_second_pass")
async def test_a_stepped_sweep_runs_no_pass_at_boot_and_a_timed_one_runs_as_today(tmp_path: Path) -> None:
    close_drain, event_derivation = _CountingReconciler(), _CountingReconciler()
    services = _FakeProcess(work_sources=_FakeWorkSources(), close_drain=close_drain, event_derivation=event_derivation)
    config = HubConfig(
        root=tmp_path, db_url="sqlite:///:memory:", sweeps=SweepModes({SweepName.CLOSE_DRAIN: SweepMode.STEPPED})
    )

    async with lifespan(_FakeApp(services, config)):
        await asyncio.sleep(0.05)

    assert close_drain.calls == 0
    assert event_derivation.calls == 1


async def test_a_timed_pass_that_meets_a_held_lock_skips_its_interval() -> None:
    reconciler = _CountingReconciler()
    locks = SweepLocks()
    roster = SweepRoster(
        every_tenant={SweepName.CLOSE_DRAIN: reconciler},
        one_tenant={},
        locks=locks,
        clock=FixedClock(datetime(2026, 1, 1, tzinfo=UTC)),
    )
    shutdown = asyncio.Event()

    with capture_logs() as logs, locks.hold(SweepName.CLOSE_DRAIN):
        task = asyncio.ensure_future(
            Sweep(SweepName.CLOSE_DRAIN, lambda: roster.pass_every_tenant(SweepName.CLOSE_DRAIN), 3600, shutdown).run()
        )
        await asyncio.sleep(0.05)
        shutdown.set()
        await asyncio.wait_for(task, timeout=1.0)

    assert reconciler.calls == 0
    assert [(entry["event"], entry.get("reason")) for entry in logs] == [("sweep pass skipped", "in progress")]
