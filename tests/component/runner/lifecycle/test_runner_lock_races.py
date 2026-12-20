"""The decisions that share the runner's lock, raced on two threads against one store: a takeover open against a tick's
lease mint, a requeue and an ask against a takeover or a binding recovery, and the
ceiling's brake engagement against the operator's lift. Each first decision is paused inside its unit,
after it has read what it decides on; the second must wait on the lock and, once the first commits, see what it wrote.
On SQLite the unit's writer lock serializes the two as well, so these prove each decision reads inside its unit; the
runner key's own exclusion on Postgres is proven by the store's lock tests."""

from __future__ import annotations

import threading
from collections.abc import Callable, Generator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from tests.support.runner_fakes import (
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    SqlAlchemyRunnerStore,
    make_context,
    make_envelope,
    make_store,
    single_workspace,
)
from tests.support.runner_mint import new_mint
from tests.support.runner_units import bound_runner_id, pause_service_over
from tests.support.takeover_unit import held_reads
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.runner.environments.provider import AcquiredEnvironment
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.harness.registry import HarnessBinding, HarnessRegistry
from winter_fleet.runner.hub.client import HubClientError
from winter_fleet.runner.leases.asks import AskDuringRecovery, AskService
from winter_fleet.runner.leases.model import ClosedLease, NewLease
from winter_fleet.runner.leases.worker_lease import WorkerLease
from winter_fleet.runner.lifecycle.binding_recovery import BindingRecoverySweep
from winter_fleet.runner.lifecycle.spawn import Spawner
from winter_fleet.runner.lifecycle.takeover import ChunkNotTakeable, TakeoverOpenScope, TakeoverService
from winter_fleet.runner.node_steps.chunk_state import ChunkState
from winter_fleet.runner.operator.requeue import RequeueBlockedByOpenTakeover, RequeueScope, RequeueService

_NOW = datetime(2026, 12, 14, 12, 0, 0, tzinfo=UTC)
_LATER = _NOW + timedelta(minutes=1)
_HANDLE = WorkerHandle(session_id="sess-b", pid=200, process_start_time="start-200", pgid=200)
_WAIT = 10.0


class _Pause:
    """Pauses the first call of one store read made on a chosen thread, after the read returns, until released."""

    def __init__(self) -> None:
        self.thread: threading.Thread | None = None
        self.reached = threading.Event()
        self.release = threading.Event()
        self._done = False

    def wrap(self, read: Callable[..., Any], *, inside_unit: bool = True) -> Callable[..., Any]:
        def paused(*args: Any, **kwargs: Any) -> Any:
            result = read(*args, **kwargs)
            if (
                not self._done
                and threading.current_thread() is self.thread
                and (not inside_unit or kwargs.get("transaction") is not None)
            ):
                self._done = True
                self.reached.set()
                assert self.release.wait(_WAIT), "the paused decision was never released"
            return result

        return paused


@contextmanager
def _two_threads() -> Generator[ThreadPoolExecutor]:
    executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="runner-lock-race")
    try:
        yield executor
    finally:
        executor.shutdown(wait=True)


def _race(pause: _Pause, first: Callable[[], Any], second: Callable[[], Any]) -> tuple[Future[Any], Future[Any]]:
    """Run ``first`` until it pauses inside its unit, then ``second``, which must still be waiting on the lock a beat
    later; release ``first`` and answer both outcomes."""
    with _two_threads() as executor:

        def run_first() -> Any:
            pause.thread = threading.current_thread()
            return first()

        first_done = executor.submit(run_first)
        assert pause.reached.wait(_WAIT), "the first decision never reached its pause"
        second_done = executor.submit(second)
        with pytest.raises(TimeoutError):
            second_done.result(timeout=0.5)
        assert not second_done.done(), "the second decision ran through a unit holding the runner's lock"
        pause.release.set()
        first_done.exception(timeout=_WAIT)
        second_done.exception(timeout=_WAIT)
    return first_done, second_done


def _store(tmp_path: Path) -> SqlAlchemyRunnerStore:
    return make_store(f"sqlite:///{tmp_path / 'runner.db'}")


def _seed_live_lease(store: SqlAlchemyRunnerStore) -> None:
    """``lease_1`` at epoch 1 on ``ch_1``, spawned as pid 100 and bound to ``e1``."""
    store.record_mint(new_mint(NewLease("lease_1", "ch_1", "gr_1", "nd_build", "build", 1, 2, _NOW)))
    store.record_spawn(
        "lease_1",
        pid=100,
        process_start_time="start-100",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
    )
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")


def _open_scope(store: SqlAlchemyRunnerStore) -> TakeoverOpenScope:
    """The edge resolution ``chunk_scope.takeover_open_scope`` performs, before either decision writes."""
    active = store.active_lease_for_chunk("ch_1")
    return TakeoverOpenScope(
        chunk_id="ch_1",
        open_takeover=store.open_takeover_for_chunk("ch_1"),
        bindings=store.bindings_for_chunk("ch_1"),
        active_lease=active,
        latest_lease_with_session=store.latest_lease_with_session_for_chunk("ch_1"),
        latest_epoch=store.latest_epoch("ch_1"),
        active_parked=active is not None and active.lease_id in store.parked_lease_ids(),
        submission_pending=active is not None and active.lease_id in store.pending_submission_lease_ids(),
        workspace_id="ws1",
        binding_ids=store.held_binding_ids("ch_1"),
    )


def _takeover(store: SqlAlchemyRunnerStore, probe: FakeProbe) -> TakeoverService:
    return TakeoverService(
        FixedClock(_NOW),
        probe,
        takeover=store,
        held=held_reads(store),
        transactions=store,
        runner_id=bound_runner_id(store),
        elicitations=store,
        local_api_url="http://127.0.0.1:8431",
        workspaces=single_workspace(FakeProvider({})),
        harnesses_for_lease=lambda _lease_id: HarnessRegistry(
            {CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=FakeHarness(handle=_HANDLE, verdict=None))}
        ),
    )


def _mint(store: SqlAlchemyRunnerStore, probe: FakeProbe) -> Callable[[], None]:
    """The tick's fresh-epoch spawn of ``ch_1``, a minute after the seeded lease."""
    ctx = make_context(
        store,
        hub=FakeHub(),
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=probe,
        clock=FixedClock(_LATER),
    )
    envelope = make_envelope("ch_1", "build", node_id="nd_build", choices=[("pass", "ok")])
    return lambda: Spawner(ctx).spawn("ch_1", envelope, [AcquiredEnvironment("e1", "/ws/e1")], via="test")


def _epochs(store: SqlAlchemyRunnerStore) -> tuple[list[int], list[int]]:
    """Every lease epoch minted for ``ch_1``, and every fence a takeover of it took."""
    leases = [e.lease.epoch if isinstance(e, ClosedLease) else e.epoch for e in store.chunk_leases("ch_1")]
    fences = [t.fence_epoch for t in store.open_takeovers() if t.fence_epoch is not None]
    return leases, fences


def test_a_takeover_never_shares_an_epoch_with_a_tick_mint_paused_after_its_epoch_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path)
    _seed_live_lease(store)
    probe = FakeProbe(alive={(100, "start-100")})
    scope = _open_scope(store)
    pause = _Pause()
    monkeypatch.setattr(store, "latest_epoch", pause.wrap(store.latest_epoch))

    minted, opened = _race(pause, _mint(store, probe), lambda: _takeover(store, probe).open(scope, force=True))

    assert minted.exception() is None
    leases, fences = _epochs(store)
    assert sorted(leases) == [1, 2]
    # The takeover read the mint's lease under the lock: the scope it admitted changed beneath it.
    assert isinstance(opened.exception(), ChunkNotTakeable)
    assert fences == []
    assert not set(leases) & set(fences)


def test_a_tick_mint_waits_for_a_takeover_paused_after_its_epoch_read_and_mints_above_its_fence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path)
    _seed_live_lease(store)
    probe = FakeProbe(alive={(100, "start-100")})
    scope = _open_scope(store)
    pause = _Pause()
    monkeypatch.setattr(store, "latest_epoch", pause.wrap(store.latest_epoch))

    opened, minted = _race(pause, lambda: _takeover(store, probe).open(scope, force=True), _mint(store, probe))

    assert opened.exception() is None and minted.exception() is None
    leases, fences = _epochs(store)
    assert fences == [2]
    assert sorted(leases) == [1, 3]
    assert not set(leases) & set(fences)


def _seed_escalated(store: SqlAlchemyRunnerStore) -> RequeueScope:
    _seed_live_lease(store)
    store.record_closure(lease_id="lease_1", chunk_id="ch_1", node_id="nd_build", reason="escalated", closed_at=_NOW)
    return RequeueScope(chunk_id="ch_1", open_escalation=store.open_escalation_for_chunk("ch_1"))


def _requeue(store: SqlAlchemyRunnerStore) -> RequeueService:
    return RequeueService(store, store, store, store, bound_runner_id(store), FixedClock(_LATER))


def test_a_requeue_waiting_on_a_takeover_open_leaves_no_pending_mark(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path)
    requeue_scope = _seed_escalated(store)
    open_scope = _open_scope(store)
    pause = _Pause()
    monkeypatch.setattr(store, "latest_epoch", pause.wrap(store.latest_epoch))

    opened, requeued = _race(
        pause,
        lambda: _takeover(store, FakeProbe()).open(open_scope, force=False),
        lambda: _requeue(store).requeue(requeue_scope),
    )

    assert opened.exception() is None
    assert isinstance(requeued.exception(), RequeueBlockedByOpenTakeover)
    assert store.open_takeover_for_chunk("ch_1") is not None
    assert store.pending_requeue_chunk_ids() == set()


def test_a_takeover_open_waiting_on_a_requeue_is_refused_and_opens_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path)
    requeue_scope = _seed_escalated(store)
    open_scope = _open_scope(store)
    pause = _Pause()
    monkeypatch.setattr(store, "hold_facts", pause.wrap(store.hold_facts))

    requeued, opened = _race(
        pause,
        lambda: _requeue(store).requeue(requeue_scope),
        lambda: _takeover(store, FakeProbe()).open(open_scope, force=False),
    )

    assert requeued.exception() is None
    assert isinstance(opened.exception(), ChunkNotTakeable)
    assert store.open_takeover_for_chunk("ch_1") is None
    assert store.pending_requeue_chunk_ids() == {"ch_1"}


def _recovery_world(
    store: SqlAlchemyRunnerStore, monkeypatch: pytest.MonkeyPatch
) -> tuple[BindingRecoverySweep, WorkerLease]:
    """A dormant lease whose local binding ``old`` disagrees with the hub's route, so a sweep admits its recovery,
    and the hub unreachable for its release, so a recorded intent stays pending."""
    store.record_binding(chunk_id="ch", environment_id="old", workdir="/old", bound_at=_NOW, workspace_id="ws1")
    store.record_mint(new_mint(NewLease("lease", "ch", "g", "n", "node", 1, 1, _NOW)))
    hub = FakeHub()
    hub.chunks["ch"] = ChunkState(
        chunk_id="ch",
        status=ChunkStatus.RUNNING,
        route_runner_id=hub.default_runner_id,
        route_id="route",
        route_workspace_id="ws1",
        route_environment_ids=["new"],
        latest_epoch=1,
    )

    def unreachable(*_args: object, **_kwargs: object) -> bool:
        raise HubClientError("unreachable")

    monkeypatch.setattr(hub, "release_active_dormant", unreachable)
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"old": "/old", "new": "/new"}),
        probe=FakeProbe(),
        harness=FakeHarness(handle=_HANDLE, verdict=None),
    )
    lease = store.active_lease_for_chunk("ch")
    assert lease is not None
    return BindingRecoverySweep(ctx), WorkerLease(lease=lease, active=True)


def _intents(store: SqlAlchemyRunnerStore) -> int:
    """Recovery intents ever recorded, completed or not."""
    with store.engine.connect() as conn:
        return int(conn.execute(sa.text("SELECT count(*) FROM binding_recoveries")).scalar_one())


def _ask(store: SqlAlchemyRunnerStore, worker: WorkerLease) -> Callable[[], str]:
    service = AskService(store, store, store, bound_runner_id(store), FixedClock(_NOW))
    return lambda: service.record_ask(worker, question="which way?", options=[])


def test_an_ask_waiting_on_a_recovery_admission_sees_it_and_records_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path)
    sweep, worker = _recovery_world(store, monkeypatch)
    pause = _Pause()
    monkeypatch.setattr(store, "hold_facts", pause.wrap(store.hold_facts))

    swept, asked = _race(pause, sweep.run, _ask(store, worker))

    assert swept.exception() is None
    assert len(store.pending_binding_recoveries()) == 1
    assert isinstance(asked.exception(), AskDuringRecovery)
    assert store.open_asks() == []


def test_a_recovery_admission_waiting_on_an_ask_sees_it_and_records_no_intent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path)
    sweep, worker = _recovery_world(store, monkeypatch)
    pause = _Pause()
    monkeypatch.setattr(store, "hold_facts", pause.wrap(store.hold_facts))

    asked, swept = _race(pause, _ask(store, worker), sweep.run)

    assert asked.exception() is None and swept.exception() is None
    assert [ask.lease_id for ask in store.open_asks()] == ["lease"]
    assert _intents(store) == 0


def test_an_operator_lift_waiting_on_a_ceiling_engagement_reads_it_and_releases_the_brake(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path)
    service = pause_service_over(store, FixedClock(_NOW))
    pause = _Pause()
    monkeypatch.setattr(store, "local_brake", pause.wrap(store.local_brake))

    engaged, lifted = _race(
        pause,
        lambda: service.engage(by="runner-ceiling", reason="spend ceiling"),
        lambda: service.set_local_pause(paused=False, by="operator"),
    )

    assert engaged.exception() is None and lifted.exception() is None
    # A lift of a released brake writes nothing, so the resume fact shows the lift read the engagement.
    with store.engine.connect() as conn:
        facts = conn.execute(sa.text("SELECT paused, set_by, reason FROM local_pause_facts ORDER BY id")).all()
    assert [(bool(f.paused), f.set_by, f.reason) for f in facts] == [
        (True, "runner-ceiling", "spend ceiling"),
        (False, "operator", None),
    ]
