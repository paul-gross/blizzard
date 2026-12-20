"""Real-store replay of lease-less binding release intents."""

from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal
from unittest.mock import Mock

import pytest

from tests.support.runner_fakes import (
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    SqlAlchemyRunnerStore,
    make_context,
    make_envelope,
    make_store,
    runner_store_errors,
)
from tests.support.runner_mint import new_mint
from tests.support.takeover_unit import connection_for_runner, record_requeue_in_unit, record_takeover_in_unit
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.runner.environments.recovery import BindingRecovery, BindingRelease
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.hub.client import HubClientError
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.lifecycle import binding_recovery as recovery_module
from winter_fleet.runner.lifecycle.advance import AdvanceSweep
from winter_fleet.runner.lifecycle.binding_recovery import BindingRecoverySweep
from winter_fleet.runner.lifecycle.ownership_reconcile import OwnershipReconcile
from winter_fleet.runner.lifecycle.reap import ReapSweep
from winter_fleet.runner.loop.steps import Fill
from winter_fleet.runner.node_steps.chunk_state import ChunkGate, ChunkPause, ChunkState

_NOW = datetime(2026, 1, 1, tzinfo=UTC)


def test_unspawned_release_does_not_free_another_holders_environment(tmp_path: Path) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    store.record_binding(chunk_id="ch", environment_id="old", workdir="/old", bound_at=_NOW, workspace_id="ws1")
    store.record_mint(new_mint(NewLease("lease", "ch", "g", "n", "node", 1, 1, _NOW)))
    other = SqlAlchemyRunnerStore(store.engine, runner_store_errors(), "other")
    other.record_binding(chunk_id="another", environment_id="old", workdir="/old", bound_at=_NOW, workspace_id="ws1")
    hub = FakeHub()
    hub.chunks["ch"] = ChunkState(chunk_id="ch", status=ChunkStatus.READY)
    provider = FakeProvider({"old": "/old"})
    ctx = make_context(
        store,
        hub=hub,
        provider=provider,
        probe=FakeProbe(),
        harness=FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="1", pgid=1), verdict=None),
    )

    ReapSweep(ctx).run()

    assert store.active_lease_for_chunk("ch") is None
    assert store.bindings_for_chunk("ch") == []
    assert other.held_environment_ids() == ["old"]
    assert provider.released == []


@pytest.mark.parametrize("status", [ChunkStatus.RUNNING, ChunkStatus.NEEDS_HUMAN])
@pytest.mark.parametrize("paused", [False, True])
@pytest.mark.parametrize(("route_envs", "released"), [(["new"], True), (["old"], False), (None, False)])
def test_unspawned_replacement_route_reconciles_only_disjoint_occupancy(
    tmp_path: Path, status: ChunkStatus, paused: bool, route_envs: list[str] | None, released: bool
) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    store.record_binding(chunk_id="ch", environment_id="old", workdir="/old", bound_at=_NOW, workspace_id="ws1")
    store.record_binding(chunk_id="other", environment_id="other", workdir="/other", bound_at=_NOW, workspace_id="ws1")
    store.record_mint(new_mint(NewLease("lease", "ch", "g", "n", "node", 1, 1, _NOW)))
    hub = FakeHub()
    hub.chunks["ch"] = ChunkState(
        chunk_id="ch",
        status=status,
        route_runner_id="replacement-runner",
        route_id="replacement",
        route_workspace_id="ws1",
        route_environment_ids=route_envs,
        latest_epoch=2,
        pause=ChunkPause(by="operator", set_at=_NOW.isoformat()) if paused else None,
    )
    provider = FakeProvider({"old": "/old", "new": "/new", "other": "/other"})
    ctx = make_context(
        store,
        hub=hub,
        provider=provider,
        probe=FakeProbe(),
        harness=FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="1", pgid=1), verdict=None),
    )
    OwnershipReconcile(ctx).run()
    assert (store.active_lease_for_chunk("ch") is None) is released
    assert bool(store.bindings_for_chunk("ch")) is not released
    assert provider.released == (["old"] if released else [])
    assert [binding.environment_id for binding in store.bindings_for_chunk("other")] == ["other"]
    assert hub.chunks["ch"].route_id == "replacement"


def test_replacement_occupancy_is_rechecked_under_workspace_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    store.record_binding(chunk_id="ch", environment_id="old", workdir="/old", bound_at=_NOW, workspace_id="ws1")
    store.record_mint(new_mint(NewLease("lease", "ch", "g", "n", "node", 1, 1, _NOW)))
    hub = FakeHub()
    hub.chunks["ch"] = ChunkState(
        chunk_id="ch",
        status=ChunkStatus.RUNNING,
        route_runner_id="other",
        route_id="replacement",
        route_workspace_id="ws1",
        route_environment_ids=["new"],
        latest_epoch=2,
    )
    provider = FakeProvider({"old": "/old", "new": "/new"})
    ctx = make_context(
        store,
        hub=hub,
        provider=provider,
        probe=FakeProbe(),
        harness=FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="1", pgid=1), verdict=None),
    )
    original_lock = ctx.workspaces.try_acquisition_lock

    @contextmanager
    def changed_after_scan(workspace_id: str):
        with original_lock(workspace_id) as acquired:
            hub.chunks["ch"] = replace(hub.chunks["ch"], route_environment_ids=["old"])
            yield acquired

    monkeypatch.setattr(ctx.workspaces, "try_acquisition_lock", changed_after_scan)
    OwnershipReconcile(ctx).run()
    assert store.active_lease_for_chunk("ch") is not None
    assert len(store.bindings_for_chunk("ch")) == 1
    assert provider.released == []


@pytest.mark.parametrize(
    "hold", ["paused", "decision", "needs-human", "missing-occupancy", "missing-route", "missing-workspace"]
)
def test_unspawned_same_runner_ambiguous_or_human_route_holds_until_actionable(tmp_path: Path, hold: str) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    store.record_binding(chunk_id="ch", environment_id="old", workdir="/old", bound_at=_NOW, workspace_id="ws1")
    store.record_mint(new_mint(NewLease("lease", "ch", "g", "n", "node", 1, 1, _NOW)))
    hub = FakeHub()
    hub.chunks["ch"] = ChunkState(
        chunk_id="ch",
        status=ChunkStatus.NEEDS_HUMAN if hold == "needs-human" else ChunkStatus.RUNNING,
        route_runner_id=hub.default_runner_id,
        route_id=None if hold == "missing-route" else "route",
        route_workspace_id=None if hold == "missing-workspace" else "ws1",
        route_environment_ids=None if hold == "missing-occupancy" else ["old"],
        latest_epoch=1,
        pause=ChunkPause("operator", _NOW.isoformat()) if hold == "paused" else None,
        decision=ChunkGate("gate", "node", 1) if hold == "decision" else None,
    )
    provider = FakeProvider({"old": "/old", "new": "/new"})
    ctx = make_context(
        store,
        hub=hub,
        provider=provider,
        probe=FakeProbe(),
        harness=FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="1", pgid=1), verdict=None),
    )
    ReapSweep(ctx).run()
    OwnershipReconcile(ctx).run()
    BindingRecoverySweep(ctx).run()
    assert store.active_lease_for_chunk("ch") is not None
    assert len(store.bindings_for_chunk("ch")) == 1
    assert provider.released == []
    assert store.pending_binding_recoveries() == []

    hub.chunks["ch"] = replace(
        hub.chunks["ch"],
        status=ChunkStatus.RUNNING,
        route_id="route",
        route_workspace_id="ws1",
        route_environment_ids=["new"],
        pause=None,
        decision=None,
    )
    BindingRecoverySweep(ctx).run()
    assert store.active_lease_for_chunk("ch") is None
    assert store.bindings_for_chunk("ch") == []
    assert provider.released == ["old"]


@pytest.mark.parametrize("local", [(), ("one",), ("one", "two")])
def test_unspawned_occupancy_is_gated_and_mismatch_converges(tmp_path: Path, local: tuple[str, ...]) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    for name in local:
        store.record_binding(chunk_id="ch", environment_id=name, workdir=f"/{name}", bound_at=_NOW, workspace_id="ws1")
    store.record_binding(chunk_id="other", environment_id="other", workdir="/other", bound_at=_NOW, workspace_id="ws1")
    store.record_mint(new_mint(NewLease("lease", "ch", "g", "n", "node", 1, 1, _NOW)))
    hub = FakeHub()
    hub.chunks["ch"] = ChunkState(
        chunk_id="ch",
        status=ChunkStatus.RUNNING,
        route_runner_id=hub.default_runner_id,
        route_id="route",
        route_workspace_id="ws1",
        route_environment_ids=["one", "two"],
        latest_epoch=1,
    )
    provider = FakeProvider({"one": "/one", "two": "/two", "other": "/other"})
    harness = FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="1", pgid=1), verdict=None)
    ctx = make_context(store, hub=hub, provider=provider, harness=harness, probe=FakeProbe())
    if len(local) < 2:
        ReapSweep(ctx).run()
        AdvanceSweep(ctx).run()
        lease = store.active_lease_for_chunk("ch")
        assert lease is not None and lease.pid is None
        BindingRecoverySweep(ctx).run()
        assert store.active_lease_for_chunk("ch") is None
        assert store.bindings_for_chunk("ch") == []
        assert set(provider.released) == set(local)
        assert store.pending_binding_recoveries() == []
        assert hub.chunks["ch"].status == ChunkStatus.READY
    else:
        BindingRecoverySweep(ctx).run()
        assert store.active_lease_for_chunk("ch") is not None
        assert len(store.bindings_for_chunk("ch")) == 2
        assert provider.released == []
    assert [b.environment_id for b in store.bindings_for_chunk("other")] == ["other"]


def test_unspawned_mismatch_retains_binding_on_ambiguous_hub_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    store.record_binding(chunk_id="ch", environment_id="one", workdir="/one", bound_at=_NOW, workspace_id="ws1")
    store.record_mint(new_mint(NewLease("lease", "ch", "g", "n", "node", 1, 1, _NOW)))
    hub = FakeHub()
    hub.chunks["ch"] = ChunkState(
        chunk_id="ch",
        status=ChunkStatus.RUNNING,
        route_runner_id=hub.default_runner_id,
        route_id="route",
        route_workspace_id="ws1",
        route_environment_ids=["one", "two"],
        latest_epoch=1,
    )
    provider = FakeProvider({"one": "/one"})
    ctx = make_context(
        store,
        hub=hub,
        provider=provider,
        probe=FakeProbe(),
        harness=FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="1", pgid=1), verdict=None),
    )

    def unavailable(*_args: object, **_kwargs: object) -> bool:
        raise HubClientError("ambiguous")

    with monkeypatch.context() as patch:
        patch.setattr(hub, "release_active_dormant", unavailable)
        BindingRecoverySweep(ctx).run()
        assert len(store.pending_binding_recoveries()) == 1
        assert store.active_lease_for_chunk("ch") is not None
        assert len(store.bindings_for_chunk("ch")) == 1
        assert provider.released == []
    BindingRecoverySweep(ctx).run()
    assert store.pending_binding_recoveries() == []
    assert store.active_lease_for_chunk("ch") is None
    assert provider.released == ["one"]


@pytest.mark.parametrize(
    ("status", "route_id", "runner", "route_envs", "cleaned"),
    [
        (ChunkStatus.READY, None, None, None, True),
        (ChunkStatus.DONE, None, None, None, True),
        (ChunkStatus.STOPPED, None, None, None, True),
        (ChunkStatus.RUNNING, "new", "other", ["different"], True),
        (ChunkStatus.RUNNING, "new", "other", ["old"], False),
        (ChunkStatus.RUNNING, "new", "other", None, False),
        (ChunkStatus.RUNNING, "new", "self", None, False),
        (ChunkStatus.RUNNING, "new", "self", ["old", "new"], False),
    ],
)
def test_recovery_replay_cleans_only_after_tenure_is_proven_ended(
    tmp_path: Path,
    status: ChunkStatus,
    route_id: str | None,
    runner: str | None,
    route_envs: list[str] | None,
    cleaned: bool,
) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    store.record_binding(chunk_id="ch", environment_id="old", workdir="/old", bound_at=_NOW, workspace_id="ws1")
    store.record_mint(new_mint(NewLease("lease", "ch", "g", "n", "node", 1, 1, _NOW)))
    intent = BindingRecovery("ch", "lease", "route", 1, "ws1", ("new",), store.held_binding_ids("ch"))
    with connection_for_runner(store) as unit:
        store.record_binding_recovery(intent, recorded_at=_NOW, transaction=unit)
    store.record_closure(lease_id="lease", chunk_id="ch", node_id="n", reason="released", closed_at=_NOW)
    hub = FakeHub()
    if runner == "self":
        runner = hub.default_runner_id
    hub.chunks["ch"] = ChunkState(
        chunk_id="ch",
        status=status,
        route_id=route_id,
        route_runner_id=runner,
        route_workspace_id="ws1" if route_id else None,
        route_environment_ids=route_envs,
    )
    provider = FakeProvider({"old": "/old"})
    ctx = make_context(
        store,
        hub=hub,
        provider=provider,
        probe=FakeProbe(),
        harness=FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="1", pgid=1), verdict=None),
    )
    BindingRecoverySweep(ctx).run()
    assert bool(store.bindings_for_chunk("ch")) is not cleaned
    assert bool(store.pending_binding_recoveries()) is not cleaned
    assert provider.released == (["old"] if cleaned else [])


@pytest.mark.parametrize("kind", ["throttled", "incomplete-binding"])
def test_accepted_release_survives_workspace_lock_contention(
    tmp_path: Path, kind: Literal["throttled", "incomplete-binding"], monkeypatch: pytest.MonkeyPatch
) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    store.record_binding(chunk_id="ch", environment_id="old", workdir="/old", bound_at=_NOW, workspace_id="ws1")
    store.set_route_token("ch", token="token", at=_NOW)
    hub = FakeHub()
    hub.chunks["ch"] = ChunkState(
        chunk_id="ch",
        status=ChunkStatus.RUNNING,
        route_runner_id=hub.default_runner_id,
        route_id="route",
        route_workspace_id="ws1",
        route_environment_ids=["old" if kind == "throttled" else "new"],
        latest_epoch=2,
    )
    provider = FakeProvider({"old": "/old"})
    ctx = make_context(
        store,
        hub=hub,
        provider=provider,
        harness=FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="1", pgid=1), verdict=None),
        probe=FakeProbe(),
    )

    @contextmanager
    def unavailable(_self: object, _workspace_id: str):
        yield False

    with monkeypatch.context() as patch:
        patch.setattr(type(ctx.workspaces), "try_acquisition_lock", unavailable)
        assert BindingRecoverySweep(ctx).begin_release("ch", hub.chunks["ch"], kind=kind)
        assert hub.chunks["ch"].status == ChunkStatus.READY
        assert len(store.pending_binding_releases()) == 1
        assert store.bindings_for_chunk("ch")
    BindingRecoverySweep(ctx).run()
    assert store.pending_binding_releases() == []
    assert store.bindings_for_chunk("ch") == []
    assert provider.released == ["old"]


@pytest.mark.parametrize("kind", ["throttled", "incomplete-binding"])
def test_lost_ack_replays_from_persisted_intent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: Literal["throttled", "incomplete-binding"]
) -> None:
    path = tmp_path / "runner.db"
    store = make_store(f"sqlite:///{path}")
    store.record_binding(chunk_id="ch", environment_id="old", workdir="/old", bound_at=_NOW, workspace_id="ws1")
    store.set_route_token("ch", token="token", at=_NOW)
    hub = FakeHub()
    hub.chunks["ch"] = ChunkState(
        chunk_id="ch",
        status=ChunkStatus.RUNNING,
        route_runner_id=hub.default_runner_id,
        route_id="route",
        route_workspace_id="ws1",
        route_environment_ids=["old" if kind == "throttled" else "new"],
        latest_epoch=2,
    )
    provider = FakeProvider({"old": "/old"})
    harness = FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="1", pgid=1), verdict=None)
    ctx = make_context(store, hub=hub, provider=provider, harness=harness, probe=FakeProbe())
    release = hub.release_throttled

    def lost_ack(chunk_id: str, *, epoch: int, route_id: str, route_token: str) -> bool:
        assert release(chunk_id, epoch=epoch, route_id=route_id, route_token=route_token)
        raise HubClientError("lost response")

    incomplete = hub.release_incomplete_binding

    def lost_incomplete(chunk_id: str, **kwargs: Any) -> bool:
        assert incomplete(chunk_id, **kwargs)
        raise HubClientError("lost response")

    with monkeypatch.context() as patch:
        patch.setattr(hub, "release_throttled", lost_ack)
        patch.setattr(hub, "release_incomplete_binding", lost_incomplete)
        assert BindingRecoverySweep(ctx).begin_release("ch", hub.chunks["ch"], kind=kind)
    assert len(store.pending_binding_releases()) == 1
    reopened = make_store(f"sqlite:///{path}")
    restarted = make_context(reopened, hub=hub, provider=provider, harness=harness, probe=FakeProbe())
    BindingRecoverySweep(restarted).run()
    assert reopened.pending_binding_releases() == []
    assert reopened.bindings_for_chunk("ch") == []
    assert provider.released == ["old"]


def test_definitive_refusal_completes_intent_and_retains_binding(tmp_path: Path) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    store.record_binding(chunk_id="ch", environment_id="old", workdir="/old", bound_at=_NOW, workspace_id="ws1")
    store.set_route_token("ch", token="token", at=_NOW)
    hub = FakeHub()
    hub.release_refused.add("ch")
    hub.chunks["ch"] = ChunkState(
        chunk_id="ch",
        status=ChunkStatus.RUNNING,
        route_runner_id=hub.default_runner_id,
        route_id="route",
        route_workspace_id="ws1",
        route_environment_ids=["old"],
        latest_epoch=2,
    )
    provider = FakeProvider({"old": "/old"})
    ctx = make_context(
        store,
        hub=hub,
        provider=provider,
        probe=FakeProbe(),
        harness=FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="1", pgid=1), verdict=None),
    )
    assert BindingRecoverySweep(ctx).begin_release("ch", hub.chunks["ch"], kind="throttled")
    assert store.pending_binding_releases() == []
    assert store.bindings_for_chunk("ch")
    assert provider.released == []
    restarted = make_context(
        store,
        hub=hub,
        provider=provider,
        probe=FakeProbe(),
        harness=FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="1", pgid=1), verdict=None),
    )
    assert BindingRecoverySweep(restarted).begin_release("ch", hub.chunks["ch"], kind="throttled")
    assert store.pending_binding_releases() == []
    assert store.bindings_for_chunk("ch")
    hub.release_refused.clear()
    hub.chunks["ch"] = replace(hub.chunks["ch"], latest_epoch=3)
    assert BindingRecoverySweep(restarted).begin_release("ch", hub.chunks["ch"], kind="throttled")
    assert store.pending_binding_releases() == []
    assert store.bindings_for_chunk("ch") == []


def test_refused_throttle_does_not_hide_later_incomplete_recovery(tmp_path: Path) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    store.record_binding(chunk_id="ch", environment_id="old", workdir="/old", bound_at=_NOW, workspace_id="ws1")
    store.set_route_token("ch", token="token", at=_NOW)
    hub = FakeHub()
    hub.release_refused.add("ch")
    hub.chunks["ch"] = ChunkState(
        chunk_id="ch",
        status=ChunkStatus.RUNNING,
        route_runner_id=hub.default_runner_id,
        route_id="route",
        route_workspace_id="ws1",
        route_environment_ids=["new"],
        latest_epoch=2,
    )
    provider = FakeProvider({"old": "/old"})
    ctx = make_context(
        store,
        hub=hub,
        provider=provider,
        probe=FakeProbe(),
        harness=FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="1", pgid=1), verdict=None),
    )
    assert BindingRecoverySweep(ctx).begin_release("ch", hub.chunks["ch"], kind="throttled")
    assert store.pending_binding_releases() == []
    hub.release_refused.clear()
    assert BindingRecoverySweep(ctx).begin_release("ch", hub.chunks["ch"], kind="incomplete-binding")
    assert store.pending_binding_releases() == []
    assert store.bindings_for_chunk("ch") == []
    assert provider.released == ["old"]


def test_active_refusal_unfences_and_can_retry_same_lease_and_route(tmp_path: Path) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    store.record_binding(chunk_id="ch", environment_id="old", workdir="/old", bound_at=_NOW, workspace_id="ws1")
    store.record_mint(new_mint(NewLease("lease", "ch", "g", "n", "node", 1, 1, _NOW)))
    store.record_spawn(
        "lease",
        pid=100,
        process_start_time="start",
        pgid=100,
        spawned_at=_NOW,
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "session"),
    )
    hub = FakeHub()
    hub.release_refused.add("ch")
    hub.chunks["ch"] = ChunkState(
        chunk_id="ch",
        status=ChunkStatus.RUNNING,
        route_runner_id=hub.default_runner_id,
        route_id="route",
        route_workspace_id="ws1",
        route_environment_ids=["new"],
        latest_epoch=2,
    )
    provider = FakeProvider({"old": "/old"})
    ctx = make_context(
        store,
        hub=hub,
        provider=provider,
        probe=FakeProbe(),
        harness=FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="1", pgid=1), verdict=None),
    )
    BindingRecoverySweep(ctx).run()
    assert store.pending_binding_recoveries() == []
    assert store.active_lease_for_chunk("ch") is not None
    assert provider.released == []
    hub.release_refused.clear()
    BindingRecoverySweep(ctx).run()
    assert store.pending_binding_recoveries() == []
    assert store.active_lease_for_chunk("ch") is None
    assert provider.released == ["old"]


def test_refusal_with_concurrent_route_change_replays_before_cancelling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    store.record_binding(chunk_id="ch", environment_id="old", workdir="/old", bound_at=_NOW, workspace_id="ws1")
    store.set_route_token("ch", token="token", at=_NOW)
    hub = FakeHub()
    hub.chunks["ch"] = ChunkState(
        chunk_id="ch",
        status=ChunkStatus.RUNNING,
        route_runner_id=hub.default_runner_id,
        route_id="old-route",
        route_workspace_id="ws1",
        route_environment_ids=["old"],
        latest_epoch=2,
    )
    provider = FakeProvider({"old": "/old"})
    ctx = make_context(
        store,
        hub=hub,
        provider=provider,
        probe=FakeProbe(),
        harness=FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="1", pgid=1), verdict=None),
    )

    def changed_route(chunk_id: str, *, epoch: int, route_id: str, route_token: str) -> bool:
        hub.chunks[chunk_id] = replace(hub.chunks[chunk_id], route_id="new-route", latest_epoch=3)
        return False

    monkeypatch.setattr(hub, "release_throttled", changed_route)
    assert BindingRecoverySweep(ctx).begin_release("ch", hub.chunks["ch"], kind="throttled")
    assert len(store.pending_binding_releases()) == 1
    BindingRecoverySweep(ctx).run()
    assert store.pending_binding_releases() == []
    assert store.bindings_for_chunk("ch")
    assert provider.released == []
    assert hub.chunks["ch"].route_id == "new-route"


@pytest.mark.parametrize("definitive", [False, True])
def test_missing_chunk_requires_definitive_read_before_cleanup(tmp_path: Path, definitive: bool) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    store.record_binding(chunk_id="ch", environment_id="old", workdir="/old", bound_at=_NOW, workspace_id="ws1")
    hub = FakeHub()
    provider = FakeProvider({"old": "/old"})
    ctx = make_context(
        store,
        hub=hub,
        provider=provider,
        probe=FakeProbe(),
        harness=FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="1", pgid=1), verdict=None),
    )
    intent = BindingRelease("ch", "route", 2, "ws1", ("old",), store.held_binding_ids("ch"), "throttled")
    with connection_for_runner(store) as unit:
        store.record_binding_release(intent, recorded_at=_NOW, transaction=unit)
    if definitive:
        hub.not_found.add("ch")
    BindingRecoverySweep(ctx).run()
    assert bool(store.pending_binding_releases()) is not definitive
    assert bool(store.bindings_for_chunk("ch")) is not definitive


@pytest.mark.parametrize("replacement_env", ["old", "new"])
@pytest.mark.parametrize("replacement_active", [False, True])
def test_new_same_runner_route_never_loses_its_environment(
    tmp_path: Path, replacement_env: str, replacement_active: bool
) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    store.record_binding(chunk_id="ch", environment_id="old", workdir="/old", bound_at=_NOW, workspace_id="ws1")
    hub = FakeHub()
    hub.chunks["ch"] = ChunkState(
        chunk_id="ch",
        status=ChunkStatus.RUNNING,
        route_runner_id=hub.default_runner_id,
        route_id="new-route",
        route_workspace_id="ws1",
        route_environment_ids=[replacement_env],
        latest_epoch=3,
    )
    provider = FakeProvider({"old": "/old", "new": "/new"})
    ctx = make_context(
        store,
        hub=hub,
        provider=provider,
        probe=FakeProbe(),
        harness=FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="1", pgid=1), verdict=None),
    )
    intent = BindingRelease("ch", "old-route", 2, "ws1", ("old",), store.held_binding_ids("ch"), "throttled")
    with connection_for_runner(store) as unit:
        store.record_binding_release(intent, recorded_at=_NOW, transaction=unit)
    if replacement_active:
        store.record_mint(
            new_mint(
                NewLease(
                    lease_id="replacement",
                    chunk_id="ch",
                    graph_id="g",
                    node_id="n",
                    node_name="node",
                    epoch=3,
                    retries_max=1,
                    created_at=_NOW,
                )
            )
        )
    BindingRecoverySweep(ctx).run()
    assert hub.chunks["ch"].route_id == "new-route"
    if replacement_env == "old":
        assert store.pending_binding_releases() == []
        assert [binding.environment_id for binding in store.bindings_for_chunk("ch")] == ["old"]
        assert provider.released == []
    elif replacement_active:
        assert store.pending_binding_releases() == [intent]
        assert provider.released == []
    else:
        assert store.pending_binding_releases() == []
        assert provider.released == ["old"]


def test_partially_overlapping_replacement_route_gets_new_fenced_recovery(tmp_path: Path) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    store.record_binding(chunk_id="ch", environment_id="old", workdir="/old", bound_at=_NOW, workspace_id="ws1")
    hub = FakeHub()
    hub.chunks["ch"] = ChunkState(
        chunk_id="ch",
        status=ChunkStatus.RUNNING,
        route_runner_id=hub.default_runner_id,
        route_id="new-route",
        route_workspace_id="ws1",
        route_environment_ids=["old", "new"],
        latest_epoch=3,
    )
    provider = FakeProvider({"old": "/old", "new": "/new"})
    harness = FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="1", pgid=1), verdict=None)
    ctx = make_context(
        store,
        hub=hub,
        provider=provider,
        probe=FakeProbe(),
        harness=harness,
    )
    intent = BindingRelease("ch", "old-route", 2, "ws1", ("old",), store.held_binding_ids("ch"), "throttled")
    with connection_for_runner(store) as unit:
        store.record_binding_release(intent, recorded_at=_NOW, transaction=unit)
    BindingRecoverySweep(ctx).run()
    assert store.pending_binding_releases() == []
    assert hub.chunks["ch"].route_id == "new-route"
    assert provider.released == []
    assert store.bindings_for_chunk("ch")
    hub.envelopes["ch"] = make_envelope("ch", "build", node_id="nd_build", choices=[], epoch=3)
    Fill(ctx).run()
    assert hub.chunks["ch"].route_id is None
    assert store.pending_binding_releases() == []
    assert store.bindings_for_chunk("ch") == []
    assert provider.released == ["old"]
    assert harness.spawns == []


def test_partial_cleanup_then_overlapping_replacement_gets_fenced_recovery(tmp_path: Path) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    for name in ("a", "b"):
        store.record_binding(chunk_id="ch", environment_id=name, workdir=f"/{name}", bound_at=_NOW, workspace_id="ws1")
    hub = FakeHub()
    hub.chunks["ch"] = ChunkState(
        chunk_id="ch",
        status=ChunkStatus.RUNNING,
        route_runner_id=hub.default_runner_id,
        route_id="replacement",
        route_workspace_id="ws1",
        route_environment_ids=["b", "c"],
        latest_epoch=3,
    )
    provider = FakeProvider({"a": "/a", "b": "/b", "c": "/c"})
    harness = FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="1", pgid=1), verdict=None)
    ctx = make_context(store, hub=hub, provider=provider, probe=FakeProbe(), harness=harness)
    intent = BindingRelease("ch", "old-route", 2, "ws1", ("a", "b"), store.held_binding_ids("ch"), "throttled")
    with connection_for_runner(store) as unit:
        store.record_binding_release(intent, recorded_at=_NOW, transaction=unit)
    store.record_release(chunk_id="ch", environment_id="a", released_at=_NOW)

    BindingRecoverySweep(ctx).run()
    assert store.pending_binding_releases() == []
    assert [binding.environment_id for binding in store.bindings_for_chunk("ch")] == ["b"]
    assert hub.chunks["ch"].route_id == "replacement"
    assert provider.released == []
    assert harness.spawns == []

    hub.envelopes["ch"] = make_envelope("ch", "build", node_id="nd_build", choices=[], epoch=3)
    Fill(ctx).run()
    assert hub.chunks["ch"].route_id is None
    assert store.pending_binding_releases() == []
    assert store.bindings_for_chunk("ch") == []
    assert provider.released == ["b"]
    assert "c" not in provider.released
    assert harness.spawns == []


def test_partial_cleanup_handoff_refuses_unrecorded_new_binding(tmp_path: Path) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    for name in ("a", "b"):
        store.record_binding(chunk_id="ch", environment_id=name, workdir=f"/{name}", bound_at=_NOW, workspace_id="ws1")
    hub = FakeHub()
    hub.chunks["ch"] = ChunkState(
        chunk_id="ch",
        status=ChunkStatus.RUNNING,
        route_runner_id=hub.default_runner_id,
        route_id="replacement",
        route_workspace_id="ws1",
        route_environment_ids=["b", "c"],
        latest_epoch=3,
    )
    provider = FakeProvider({"a": "/a", "b": "/b", "c": "/c", "new": "/new"})
    ctx = make_context(
        store,
        hub=hub,
        provider=provider,
        probe=FakeProbe(),
        harness=FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="1", pgid=1), verdict=None),
    )
    intent = BindingRelease("ch", "old-route", 2, "ws1", ("a", "b"), store.held_binding_ids("ch"), "throttled")
    with connection_for_runner(store) as unit:
        store.record_binding_release(intent, recorded_at=_NOW, transaction=unit)
    store.record_release(chunk_id="ch", environment_id="a", released_at=_NOW)
    store.record_binding(chunk_id="ch", environment_id="new", workdir="/new", bound_at=_NOW, workspace_id="ws1")
    BindingRecoverySweep(ctx).run()
    assert store.pending_binding_releases() == [intent]
    assert hub.chunks["ch"].route_id == "replacement"
    assert provider.released == []


@pytest.mark.parametrize("hold", ["active", "takeover", "gate", "pause", "escalation", "requeue"])
def test_partially_overlapping_handoff_respects_human_and_live_holds(tmp_path: Path, hold: str) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    store.record_binding(chunk_id="ch", environment_id="old", workdir="/old", bound_at=_NOW, workspace_id="ws1")
    hub = FakeHub()
    hub.chunks["ch"] = ChunkState(
        chunk_id="ch",
        status=ChunkStatus.RUNNING,
        route_runner_id=hub.default_runner_id,
        route_id="new-route",
        route_workspace_id="ws1",
        route_environment_ids=["old", "new"],
        latest_epoch=3,
        decision=ChunkGate("gate", "node", 3) if hold == "gate" else None,
        pause=ChunkPause("operator", "2026-01-01T00:00:00Z") if hold == "pause" else None,
    )
    provider = FakeProvider({"old": "/old", "new": "/new"})
    ctx = make_context(
        store,
        hub=hub,
        provider=provider,
        probe=FakeProbe(),
        harness=FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="1", pgid=1), verdict=None),
    )
    intent = BindingRelease("ch", "old-route", 2, "ws1", ("old",), store.held_binding_ids("ch"), "throttled")
    if hold in ("escalation", "requeue"):
        store.record_mint(new_mint(NewLease("lease", "ch", "g", "n", "node", 1, 1, _NOW)))
        store.record_closure(lease_id="lease", chunk_id="ch", node_id="n", reason="escalated", closed_at=_NOW)
        if hold == "requeue":
            record_requeue_in_unit(store, chunk_id="ch", at=_NOW)
    with connection_for_runner(store) as unit:
        store.record_binding_release(intent, recorded_at=_NOW, transaction=unit)
    if hold == "active":
        store.record_mint(new_mint(NewLease("lease", "ch", "g", "n", "node", 3, 1, _NOW)))
    elif hold == "takeover":
        record_takeover_in_unit(
            store,
            takeover_id="takeover",
            chunk_id="ch",
            lease_id=None,
            workdir="/old",
            fence_epoch=None,
            opened_at=_NOW,
            session=SessionReference(CLAUDE_CODE_HARNESS_ID, "session"),
        )
    BindingRecoverySweep(ctx).run()
    assert store.pending_binding_releases() == [intent]
    assert hub.chunks["ch"].route_id == "new-route"
    assert provider.released == []


def test_replacement_binding_row_is_not_released_by_old_intent(tmp_path: Path) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    store.record_binding(chunk_id="ch", environment_id="old", workdir="/old", bound_at=_NOW, workspace_id="ws1")
    hub = FakeHub()
    hub.chunks["ch"] = ChunkState(
        chunk_id="ch",
        status=ChunkStatus.RUNNING,
        route_runner_id=hub.default_runner_id,
        route_id="new-route",
        route_workspace_id="ws1",
        route_environment_ids=["old"],
        latest_epoch=3,
    )
    provider = FakeProvider({"old": "/old"})
    ctx = make_context(
        store,
        hub=hub,
        provider=provider,
        probe=FakeProbe(),
        harness=FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="1", pgid=1), verdict=None),
    )
    intent = BindingRelease("ch", "old-route", 2, "ws1", ("old",), store.held_binding_ids("ch"), "throttled")
    with connection_for_runner(store) as unit:
        store.record_binding_release(intent, recorded_at=_NOW, transaction=unit)
    store.record_release(chunk_id="ch", environment_id="old", released_at=_NOW)
    store.record_binding(chunk_id="ch", environment_id="old", workdir="/old", bound_at=_NOW, workspace_id="ws1")
    replacement_ids = store.held_binding_ids("ch")
    assert replacement_ids != intent.binding_ids
    BindingRecoverySweep(ctx).run()
    assert store.pending_binding_releases() == []
    assert store.held_binding_ids("ch") == replacement_ids
    assert provider.released == []


def test_duplicate_held_rows_for_reused_environment_remain_ambiguous(tmp_path: Path) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    store.record_binding(chunk_id="ch", environment_id="old", workdir="/old", bound_at=_NOW, workspace_id="ws1")
    hub = FakeHub()
    hub.chunks["ch"] = ChunkState(
        chunk_id="ch",
        status=ChunkStatus.RUNNING,
        route_runner_id=hub.default_runner_id,
        route_id="new-route",
        route_workspace_id="ws1",
        route_environment_ids=["old"],
        latest_epoch=3,
    )
    provider = FakeProvider({"old": "/old"})
    ctx = make_context(
        store,
        hub=hub,
        provider=provider,
        probe=FakeProbe(),
        harness=FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="1", pgid=1), verdict=None),
    )
    intent = BindingRelease("ch", "old-route", 2, "ws1", ("old",), store.held_binding_ids("ch"), "throttled")
    with connection_for_runner(store) as unit:
        store.record_binding_release(intent, recorded_at=_NOW, transaction=unit)
    store.record_binding(chunk_id="ch", environment_id="old", workdir="/old", bound_at=_NOW, workspace_id="ws1")
    BindingRecoverySweep(ctx).run()
    assert store.pending_binding_releases() == [intent]
    assert provider.released == []


def test_duplicate_only_replacement_keeps_release_intent_after_restart(tmp_path: Path) -> None:
    path = tmp_path / "runner.db"
    store = make_store(f"sqlite:///{path}")
    for _ in range(2):
        store.record_binding(chunk_id="ch", environment_id="old", workdir="/old", bound_at=_NOW, workspace_id="ws1")
    intent = BindingRelease("ch", "old-route", 2, "ws1", ("old",), store.held_binding_ids("ch"), "throttled")
    with connection_for_runner(store) as unit:
        store.record_binding_release(intent, recorded_at=_NOW, transaction=unit)
    hub = FakeHub()
    hub.chunks["ch"] = ChunkState(
        chunk_id="ch",
        status=ChunkStatus.RUNNING,
        route_runner_id=hub.default_runner_id,
        route_id="new-route",
        route_workspace_id="ws1",
        route_environment_ids=["old"],
        latest_epoch=3,
    )
    provider = FakeProvider({"old": "/old"})
    reopened = make_store(f"sqlite:///{path}")
    ctx = make_context(
        reopened,
        hub=hub,
        provider=provider,
        probe=FakeProbe(),
        harness=FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="1", pgid=1), verdict=None),
    )
    BindingRecoverySweep(ctx).run()
    assert reopened.pending_binding_releases() == [intent]
    assert len(reopened.bindings_for_chunk("ch")) == 2
    assert provider.released == []


def test_active_recovery_handoff_leaves_replacement_lease_and_binding_untouched(tmp_path: Path) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    store.record_binding(chunk_id="ch", environment_id="old", workdir="/old", bound_at=_NOW, workspace_id="ws1")
    store.record_mint(new_mint(NewLease("old-lease", "ch", "g", "n", "node", 1, 1, _NOW)))
    hub = FakeHub()
    hub.chunks["ch"] = ChunkState(
        chunk_id="ch",
        status=ChunkStatus.RUNNING,
        route_runner_id=hub.default_runner_id,
        route_id="new-route",
        route_workspace_id="ws1",
        route_environment_ids=["old"],
        latest_epoch=3,
    )
    provider = FakeProvider({"old": "/old"})
    ctx = make_context(
        store,
        hub=hub,
        provider=provider,
        probe=FakeProbe(),
        harness=FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="1", pgid=1), verdict=None),
    )
    intent = BindingRecovery("ch", "old-lease", "old-route", 2, "ws1", ("old",), store.held_binding_ids("ch"))
    with connection_for_runner(store) as unit:
        store.record_binding_recovery(intent, recorded_at=_NOW, transaction=unit)
    store.record_closure(lease_id="old-lease", chunk_id="ch", node_id="n", reason="preempted", closed_at=_NOW)
    store.record_mint(new_mint(NewLease("replacement", "ch", "g", "n", "node", 3, 1, _NOW)))
    BindingRecoverySweep(ctx).run()
    assert store.pending_binding_recoveries() == []
    lease = store.active_lease_for_chunk("ch")
    assert lease is not None and lease.lease_id == "replacement"
    assert [binding.environment_id for binding in store.bindings_for_chunk("ch")] == ["old"]
    assert provider.released == []


def test_restart_finishes_partial_multi_binding_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "runner.db"
    store = make_store(f"sqlite:///{path}")
    for name in ("old-a", "old-b"):
        store.record_binding(chunk_id="ch", environment_id=name, workdir=f"/{name}", bound_at=_NOW, workspace_id="ws1")
    hub = FakeHub()
    hub.chunks["ch"] = ChunkState(
        chunk_id="ch",
        status=ChunkStatus.RUNNING,
        route_runner_id=hub.default_runner_id,
        route_id="route",
        route_workspace_id="ws1",
        route_environment_ids=["new"],
        latest_epoch=2,
    )
    provider = FakeProvider({"old-a": "/old-a", "old-b": "/old-b"})
    harness = FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="1", pgid=1), verdict=None)
    ctx = make_context(store, hub=hub, provider=provider, harness=harness, probe=FakeProbe())
    with monkeypatch.context() as patch:
        patch.setattr(recovery_module, "_CP_RELEASE_BINDING", SimpleNamespace(reached=Mock(side_effect=RuntimeError)))
        with pytest.raises(RuntimeError):
            BindingRecoverySweep(ctx).begin_release("ch", hub.chunks["ch"], kind="incomplete-binding")
    assert len(store.pending_binding_releases()) == 1
    assert len(store.bindings_for_chunk("ch")) == 1
    reopened = make_store(f"sqlite:///{path}")
    restarted = make_context(reopened, hub=hub, provider=provider, harness=harness, probe=FakeProbe())
    BindingRecoverySweep(restarted).run()
    assert reopened.pending_binding_releases() == []
    assert reopened.bindings_for_chunk("ch") == []
    assert sorted(provider.released) == ["old-a", "old-b"]


def test_gate_appearing_after_observation_refuses_incomplete_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    store.record_binding(chunk_id="ch", environment_id="old", workdir="/old", bound_at=_NOW, workspace_id="ws1")
    hub = FakeHub()
    hub.chunks["ch"] = ChunkState(
        chunk_id="ch",
        status=ChunkStatus.RUNNING,
        route_runner_id=hub.default_runner_id,
        route_id="route",
        route_workspace_id="ws1",
        route_environment_ids=["new"],
        latest_epoch=2,
    )
    provider = FakeProvider({"old": "/old"})
    ctx = make_context(
        store,
        hub=hub,
        provider=provider,
        probe=FakeProbe(),
        harness=FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="1", pgid=1), verdict=None),
    )
    release = hub.release_incomplete_binding

    def gate_then_release(chunk_id: str, **kwargs: Any) -> bool:
        hub.chunks[chunk_id] = replace(hub.chunks[chunk_id], decision=ChunkGate("gate", "node", 2))
        return release(chunk_id, **kwargs)

    monkeypatch.setattr(hub, "release_incomplete_binding", gate_then_release)
    assert BindingRecoverySweep(ctx).begin_release("ch", hub.chunks["ch"], kind="incomplete-binding")
    assert hub.chunks["ch"].route_id == "route"
    assert store.pending_binding_releases() == []
    assert provider.released == []
    monkeypatch.setattr(hub, "release_incomplete_binding", release)
    hub.chunks["ch"] = replace(hub.chunks["ch"], decision=None)
    assert BindingRecoverySweep(ctx).begin_release("ch", hub.chunks["ch"], kind="incomplete-binding")
    assert store.pending_binding_releases() == []
    assert provider.released == ["old"]
