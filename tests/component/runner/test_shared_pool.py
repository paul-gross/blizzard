"""Two runners of one host drawing from one workspace's pool never hold one environment.

Both runners share one store file, one host-store bundle and one workspace registry, as a host's runners do. Runner A's
acquisition blocks inside the provider; while it is blocked, runner B's heartbeat and outbox writes commit — no store
transaction is open across the provider's preparation — and B's own acquisition waits on the workspace's lock. Once A
binds, B acquires from what is left. The hub claim is scripted ambiguous, so each binding stays held for the check.
Driven against a real (tmp sqlite) runner store with fakes only at the seams."""

from __future__ import annotations

import dataclasses
import threading
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.support.composed_host import build_host_process, host_get, host_runners, runner_get
from tests.support.host_files import host_config_of
from tests.support.runner_fakes import (
    FIXTURE_PROJECT_ID,
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    SqlAlchemyRunnerStore,
    fixture_route,
    make_context,
    make_store,
    runner_invariant_violations,
    runner_store_errors,
    serving,
)
from tests.support.runner_mint import new_mint
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.node_steps import ApplyOutcome
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.environments.provider import AcquiredEnvironment, WorktreeTarget
from winter_fleet.runner.environments.workspaces import WorkspaceEntry, WorkspaceRegistry
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.host_config import BuiltRunner
from winter_fleet.runner.hosting.model import HaltedRunner
from winter_fleet.runner.hosting.reconcile import (
    HostRunnerRoster,
)
from winter_fleet.runner.hub.client import ClaimConflict, ClaimRequest, HubClientError, QueueEntry, RouteClaimOutcome
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.lifecycle.attempt import Attempt
from winter_fleet.runner.lifecycle.claim import InterruptedClaims, ReadyQueue
from winter_fleet.runner.lifecycle.held_chunk import HeldChunk
from winter_fleet.runner.loop.context import LoopConfig
from winter_fleet.runner.loop.tick import tick
from winter_fleet.runner.node_steps.chunk_state import ChunkState
from winter_fleet.runner.stores import HostStores, RunnerStores

_NOW = datetime(2026, 7, 13, 12, 0, 0, tzinfo=UTC)
_WAIT = 5.0


class _AmbiguousClaimHub(FakeHub):
    """A hub whose claim never answers — the binding is left held, as an ambiguous claim leaves it."""

    def claim_route(self, claim: ClaimRequest) -> RouteClaimOutcome:
        self.claims.append(claim)
        raise HubClientError("claim timed out (scripted)")


class _BlockingProvider(FakeProvider):
    """A provider whose first acquisition blocks until released, recording each acquisition it enters."""

    def __init__(self, pool: dict[str, str]) -> None:
        super().__init__(pool)
        self.entered = threading.Semaphore(0)
        self.release_first = threading.Event()
        self.acquisitions: list[str] = []
        self._first = True

    def acquire(
        self, chunk_id: str, count: int, held_ids: list[str], targets: Sequence[WorktreeTarget] = ()
    ) -> list[AcquiredEnvironment]:
        self.acquisitions.append(chunk_id)
        self.entered.release()
        if self._first:
            self._first = False
            assert self.release_first.wait(_WAIT)
        return super().acquire(chunk_id, count, held_ids, targets)


def _runner(store: SqlAlchemyRunnerStore, runner_id: str, workspaces: WorkspaceRegistry, chunk_id: str):
    hub = _AmbiguousClaimHub(default_runner_id=runner_id)
    hub.queue = [QueueEntry(chunk_id=chunk_id, graph_id="gr_1", position=0, project_id=FIXTURE_PROJECT_ID)]
    return make_context(
        store,
        hub=hub,
        provider=FakeProvider({}),
        harness=FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="t", pgid=1), verdict=None),
        probe=FakeProbe(),
        clock=FixedClock(_NOW),
        config=LoopConfig(runner_name=runner_id, runner_id=runner_id, bindings=serving(), agents=1),
        workspaces=workspaces,
    )


def test_interrupted_cleanup_does_not_free_same_chunks_other_runner_binding(tmp_path: Path) -> None:
    provider = FakeProvider({"e1": "/ws/e1"})
    workspaces = WorkspaceRegistry([WorkspaceEntry("ws1", provider, spawn_root="")])
    store_a = make_store(f"sqlite:///{tmp_path / 'runner.db'}", runner_id="r_a")
    store_b = SqlAlchemyRunnerStore(store_a.engine, runner_store_errors(), "r_b")
    for store in (store_a, store_b):
        store.record_binding(chunk_id="ch_a", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    ctx = _runner(store_a, "r_a", workspaces, "ch_a")

    InterruptedClaims(ctx)._release("ch_a", "test cleanup")  # pyright: ignore[reportPrivateUsage]

    assert store_a.held_bindings() == []
    assert len(store_b.held_bindings()) == 1
    assert provider.released == []


def test_held_chunk_release_preserves_other_runners_same_chunk_environment(tmp_path: Path) -> None:
    provider = FakeProvider({"e1": "/ws/e1"})
    workspaces = WorkspaceRegistry([WorkspaceEntry("ws1", provider, spawn_root="")])
    store_a = make_store(f"sqlite:///{tmp_path / 'runner.db'}", runner_id="r_a")
    store_b = SqlAlchemyRunnerStore(store_a.engine, runner_store_errors(), "r_b")
    for store in (store_a, store_b):
        store.record_binding(chunk_id="ch_a", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    ctx = _runner(store_a, "r_a", workspaces, "ch_a")
    HeldChunk(ctx, "ch_a").apply(ApplyOutcome.DONE, None, store_a.bindings_for_chunk("ch_a"))
    assert store_a.held_bindings() == []
    assert len(store_b.held_bindings()) == 1
    assert provider.released == []


def test_held_chunk_release_waits_for_workspace_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    provider = FakeProvider({"e1": "/ws/e1"})
    workspaces = WorkspaceRegistry([WorkspaceEntry("ws1", provider, spawn_root="")])
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}", runner_id="r_a")
    store.record_binding(chunk_id="ch_a", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    ctx = _runner(store, "r_a", workspaces, "ch_a")

    @contextmanager
    def unavailable(_workspace_id: str) -> Generator[bool, None, None]:
        yield False

    with monkeypatch.context() as patch:
        patch.setattr(workspaces, "try_acquisition_lock", unavailable)
        HeldChunk(ctx, "ch_a").apply(ApplyOutcome.DONE, None, store.bindings_for_chunk("ch_a"))
    assert len(store.held_bindings()) == 1
    assert provider.released == []
    HeldChunk(ctx, "ch_a").apply(ApplyOutcome.DONE, None, store.bindings_for_chunk("ch_a"))
    assert store.held_bindings() == []
    assert provider.released == ["e1"]


@pytest.mark.parametrize("workspace_id", [None, "missing"])
def test_held_chunk_release_keeps_binding_without_workspace_provider(tmp_path: Path, workspace_id: str | None) -> None:
    provider = FakeProvider({"e1": "/ws/e1"})
    workspaces = WorkspaceRegistry([WorkspaceEntry("ws1", provider, spawn_root="")])
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}", runner_id="r_a")
    store.record_binding(
        chunk_id="ch_a", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id=workspace_id
    )
    ctx = _runner(store, "r_a", workspaces, "ch_a")
    HeldChunk(ctx, "ch_a").apply(ApplyOutcome.DONE, None, store.bindings_for_chunk("ch_a"))
    assert len(store.held_bindings()) == 1
    assert provider.released == []


@pytest.mark.parametrize("new_workspace", ["ws2", None])
@pytest.mark.parametrize("cleanup", ["held", "interrupted"])
def test_held_chunk_release_refuses_a_binding_added_outside_locked_workspaces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, new_workspace: str | None, cleanup: str
) -> None:
    provider_a = FakeProvider({"e1": "/ws/e1"})
    provider_b = FakeProvider({"e2": "/other/e2"})
    workspaces = WorkspaceRegistry(
        [WorkspaceEntry("ws1", provider_a, spawn_root=""), WorkspaceEntry("ws2", provider_b, spawn_root="")]
    )
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}", runner_id="r_a")
    store.record_binding(chunk_id="ch_a", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    ctx = _runner(store, "r_a", workspaces, "ch_a")
    original_lock = workspaces.try_acquisition_lock

    @contextmanager
    def racing_lock(workspace_id: str) -> Generator[bool, None, None]:
        with original_lock(workspace_id) as acquired:
            store.record_binding(
                chunk_id="ch_a", environment_id="e2", workdir="/other/e2", bound_at=_NOW, workspace_id=new_workspace
            )
            yield acquired

    monkeypatch.setattr(workspaces, "try_acquisition_lock", racing_lock)
    if cleanup == "held":
        HeldChunk(ctx, "ch_a").apply(ApplyOutcome.DONE, None, store.bindings_for_chunk("ch_a"))
    else:
        InterruptedClaims(ctx)._release("ch_a", "test cleanup")  # pyright: ignore[reportPrivateUsage]
    assert {binding.environment_id for binding in store.held_bindings()} == {"e1", "e2"}
    assert provider_a.released == []
    assert provider_b.released == []


def test_abandon_defers_closure_until_workspace_lock_is_available(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = FakeProvider({"e1": "/ws/e1"})
    workspaces = WorkspaceRegistry([WorkspaceEntry("ws1", provider, spawn_root="")])
    store_a = make_store(f"sqlite:///{tmp_path / 'runner.db'}", runner_id="r_a")
    store_b = SqlAlchemyRunnerStore(store_a.engine, runner_store_errors(), "r_b")
    for store in (store_a, store_b):
        store.record_binding(chunk_id="ch_a", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    store_a.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_a",
                chunk_id="ch_a",
                graph_id="gr_1",
                node_id="nd_1",
                node_name="build",
                epoch=1,
                retries_max=2,
                created_at=_NOW,
            )
        )
    )
    hub = FakeHub(default_runner_id="r_a")
    hub.chunks["ch_a"] = ChunkState(chunk_id="ch_a", status=ChunkStatus.READY)
    ctx = dataclasses.replace(_runner(store_a, "r_a", workspaces, "ch_a"), hub=hub)
    lease = store_a.active_lease("lease_a")
    assert lease is not None

    @contextmanager
    def unavailable(_workspace_id: str) -> Generator[bool, None, None]:
        yield False

    with monkeypatch.context() as patch:
        patch.setattr(workspaces, "try_acquisition_lock", unavailable)
        Attempt(ctx, lease).abandon(via="test")
    assert store_a.active_lease("lease_a") is not None
    assert len(store_a.held_bindings()) == 1
    assert provider.released == []
    Attempt(ctx, lease).abandon(via="test")
    assert store_a.active_lease("lease_a") is None
    assert store_a.held_bindings() == []
    assert len(store_b.held_bindings()) == 1
    assert provider.released == []


def test_fresh_acquisition_refuses_same_chunk_held_by_another_runner(tmp_path: Path) -> None:
    class IgnoresHeld(FakeProvider):
        def acquire(
            self, chunk_id: str, count: int, held_ids: list[str], targets: Sequence[WorktreeTarget] = ()
        ) -> list[AcquiredEnvironment]:
            return [AcquiredEnvironment("e1", "/ws/e1")]

    provider = IgnoresHeld({"e1": "/ws/e1"})
    workspaces = WorkspaceRegistry([WorkspaceEntry("ws1", provider, spawn_root="")])
    store_a = make_store(f"sqlite:///{tmp_path / 'runner.db'}", runner_id="r_a")
    store_b = SqlAlchemyRunnerStore(store_a.engine, runner_store_errors(), "r_b")
    store_b.record_binding(chunk_id="ch_a", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")
    ctx = _runner(store_a, "r_a", workspaces, "ch_a")

    assert not ReadyQueue.peeked(ctx, (fixture_route(),)).claim_one()
    assert store_a.held_bindings() == []
    assert len(store_b.held_bindings()) == 1
    assert provider.released == []


def test_refused_claim_does_not_free_same_chunks_other_runner_binding(tmp_path: Path) -> None:
    provider = FakeProvider({"e1": "/ws/e1"})
    workspaces = WorkspaceRegistry([WorkspaceEntry("ws1", provider, spawn_root="")])
    store_a = make_store(f"sqlite:///{tmp_path / 'runner.db'}", runner_id="r_a")
    store_b = SqlAlchemyRunnerStore(store_a.engine, runner_store_errors(), "r_b")

    class Hub(FakeHub):
        def claim_route(self, claim: ClaimRequest) -> RouteClaimOutcome:
            store_b.record_binding(
                chunk_id=claim.chunk_id, environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1"
            )
            return RouteClaimOutcome(conflict=ClaimConflict(chunk_id=claim.chunk_id, held_by_runner_id="r_b"))

    hub = Hub(default_runner_id="r_a")
    hub.queue = [QueueEntry(chunk_id="ch_a", graph_id="gr_1", position=0, project_id=FIXTURE_PROJECT_ID)]
    ctx = dataclasses.replace(_runner(store_a, "r_a", workspaces, "ch_a"), hub=hub)
    ReadyQueue.peeked(ctx, (fixture_route(),)).claim_one()
    assert store_a.held_bindings() == []
    assert len(store_b.held_bindings()) == 1
    assert provider.released == []


def test_two_runners_on_one_workspace_never_hold_one_environment(tmp_path: Path) -> None:
    provider = _BlockingProvider({"e1": "/ws/e1", "e2": "/ws/e2"})
    workspaces = WorkspaceRegistry([WorkspaceEntry("ws1", provider, spawn_root="")])
    store_a = make_store(f"sqlite:///{tmp_path / 'runner.db'}", runner_id="r_a")
    store_b = SqlAlchemyRunnerStore(store_a.engine, runner_store_errors(), "r_b")
    ctx_a = _runner(store_a, "r_a", workspaces, "ch_a")
    ctx_b = dataclasses.replace(_runner(store_b, "r_b", workspaces, "ch_b"), host_stores=ctx_a.host_stores)

    runner_a = threading.Thread(target=lambda: ReadyQueue.peeked(ctx_a, (fixture_route(),)).claim_one())
    runner_a.start()
    assert provider.entered.acquire(timeout=_WAIT)  # A is inside the provider, holding the workspace's lock

    ctx_b.host_stores.daemon_liveness.record_daemon_liveness(alive_at=_NOW)
    seq = ctx_b.stores.outbound.enqueue_outbound(
        kind="lease.minted", chunk_id="ch_b", lease_id=None, payload="{}", created_at=_NOW
    )
    assert [row.seq for row in store_b.pending_outbound()] == [seq]

    # B cannot take the lock: its claim is "nothing this tick" and never enters the provider.
    assert not ReadyQueue.peeked(ctx_b, (fixture_route(),)).claim_one()
    assert provider.acquisitions == ["ch_a"]

    provider.release_first.set()
    runner_a.join(_WAIT)
    assert not runner_a.is_alive()
    ReadyQueue.peeked(ctx_b, (fixture_route(),)).claim_one()

    held = {
        binding.chunk_id: binding.environment_id
        for binding in ctx_a.host_stores.runner_audit.held_workspace_bindings("ws1")
    }
    assert held == {"ch_a": "e1", "ch_b": "e2"}
    assert [v for v in runner_invariant_violations(store_a) if v.invariant == "runner:unique-env-binding"] == []


def test_a_halted_runners_unreleased_binding_is_excluded_from_its_siblings_pool(tmp_path: Path) -> None:
    provider = FakeProvider({"e1": "/ws/e1", "e2": "/ws/e2"})
    workspaces = WorkspaceRegistry([WorkspaceEntry("ws1", provider, spawn_root="")])
    store_a = make_store(f"sqlite:///{tmp_path / 'runner.db'}", runner_id="r_a")
    store_b = SqlAlchemyRunnerStore(store_a.engine, runner_store_errors(), "r_b")
    ctx_a = _runner(store_a, "r_a", workspaces, "ch_a")
    ReadyQueue.peeked(ctx_a, (fixture_route(),)).claim_one()

    # Restart the host with A halted and unbuilt, but with its persisted binding intact.
    config = RunnerConfig(root=tmp_path, db_url=f"sqlite:///{tmp_path / 'runner.db'}", hub_url="http://127.0.0.1:9")
    halted = HaltedRunner("r_a", "r_a", ("has no hub token",))
    host = build_host_process(
        host_config_of(config),
        [BuiltRunner("r_b", dataclasses.replace(config, runner_id="r_b"))],
        halted=(halted,),
    )
    try:
        assert host_get(host, HostRunnerRoster).halted == (halted,)
        assert [runner.runner_id for runner in host_runners(host)] == ["r_b"]
        ctx_b = dataclasses.replace(
            _runner(store_b, "r_b", workspaces, "ch_b"),
            stores=runner_get(host_runners(host)[0], RunnerStores),
            host_stores=host_get(host, HostStores),
        )
        assert [
            (b.chunk_id, b.environment_id)
            for b in host_get(host, HostStores).runner_audit.held_workspace_bindings("ws1")
        ] == [("ch_a", "e1")]
        ReadyQueue.peeked(ctx_b, (fixture_route(),)).claim_one()

        held = {
            b.chunk_id: b.environment_id for b in host_get(host, HostStores).runner_audit.held_workspace_bindings("ws1")
        }
        assert held == {"ch_a": "e1", "ch_b": "e2"}
        assert [v for v in runner_invariant_violations(store_a) if v.invariant == "runner:unique-env-binding"] == []
    finally:
        host.close()


def test_a_runner_that_cannot_take_the_workspace_lock_still_finishes_its_tick(tmp_path: Path) -> None:
    provider = _BlockingProvider({"e1": "/ws/e1", "e2": "/ws/e2"})
    workspaces = WorkspaceRegistry([WorkspaceEntry("ws1", provider, spawn_root="")])
    store_a = make_store(f"sqlite:///{tmp_path / 'runner.db'}", runner_id="r_a")
    store_b = SqlAlchemyRunnerStore(store_a.engine, runner_store_errors(), "r_b")
    ctx_a = _runner(store_a, "r_a", workspaces, "ch_a")
    ctx_b = dataclasses.replace(_runner(store_b, "r_b", workspaces, "ch_b"), host_stores=ctx_a.host_stores)

    runner_a = threading.Thread(target=lambda: ReadyQueue.peeked(ctx_a, (fixture_route(),)).claim_one())
    runner_a.start()
    assert provider.entered.acquire(timeout=_WAIT)  # A is inside the provider, holding the workspace's lock

    ticking = threading.Thread(target=lambda: tick(ctx_b))
    ticking.start()
    ticking.join(_WAIT)
    try:
        assert not ticking.is_alive()  # B's tick returned while A held the lock
        assert provider.acquisitions == ["ch_a"]
    finally:
        provider.release_first.set()
        runner_a.join(_WAIT)
