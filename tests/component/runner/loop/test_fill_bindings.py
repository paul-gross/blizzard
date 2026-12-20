"""FILL shares one agent count across the runner's bindings: each free agent sends one peek naming the projects whose
workspace has a free environment, and the chunk the hub returns is claimed into its own project's workspace.

A runner here binds ``pr_a`` to ``ws_a`` and ``pr_b`` to ``ws_b``. The hub's ready-queue order alone picks the project;
a workspace with no free environment drops out of the peek; one found out of environments at acquisition drops out for
the rest of the tick; against a hub too old to narrow the peek, an entry outside the named projects ends the fill; and
two bindings resolving to one project stop every claim, named in the runner's status. Driven against a real (tmp
sqlite) runner store with fakes at the seams."""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

import winter_fleet.runner.loop_wiring as loop_wiring
from tests.support.composed_host import build_host_process, host_runners, runner_child, runner_get
from tests.support.config_inputs import load_host_config
from tests.support.host_files import TEST_RUNNER_ID, write_minimal_host
from tests.support.host_seed import seed_runners
from tests.support.hub_tokens import seal_runner_token
from tests.support.loop_roots import stepper_of
from tests.support.runner_fakes import (
    FIXTURE_RUNNER_ID,
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    SqlAlchemyRunnerStore,
    claimed_outcome,
    make_context,
    make_envelope,
    make_store,
    record_usage,
    registered_identity,
)
from tests.support.runner_mint import new_mint
from tests.support.runner_units import record_served_answer, runner_settings_unit
from tests.support.status_settings import fixed_status_settings
from tests.support.takeover_unit import record_binding_recovery_in_unit, record_requeue_in_unit, record_takeover_in_unit
from tests.support.winter_provider_fakes import FakeGit, FakeWinter
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.clock import FixedClock, SystemClock
from winter_fleet.foundation.node_steps import ApplyOutcome
from winter_fleet.foundation.settings_record.vocabulary import Change
from winter_fleet.foundation.sweep_passes import SweepPassOutcome
from winter_fleet.runner.environments.internal.winter_provider import WinterWorkspaceProvider
from winter_fleet.runner.environments.provider import AcquiredEnvironment, WorkspaceAcquisitionError, WorktreeTarget
from winter_fleet.runner.environments.recovery import BindingRecovery
from winter_fleet.runner.environments.workspaces import IWorkspaces, WorkspaceEntry, WorkspaceRegistry
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.harness.registry import HarnessBinding, HarnessRegistry
from winter_fleet.runner.harness.usage import UsageSample
from winter_fleet.runner.hub.client import (
    BindingDeclaration,
    ClaimRequest,
    HubClientError,
    QueueEntry,
    RouteClaimOutcome,
)
from winter_fleet.runner.hub.identity import RunnerIdentity
from winter_fleet.runner.hub.served_projects import ServedProject
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.lifecycle.attempt import Attempt
from winter_fleet.runner.lifecycle.dormant import DormantSession
from winter_fleet.runner.lifecycle.fill import BindingFill
from winter_fleet.runner.lifecycle.held_chunk import HeldChunk
from winter_fleet.runner.lifecycle.routing import RoutingConflict
from winter_fleet.runner.loop.context import LoopConfig, LoopContext
from winter_fleet.runner.loop.steps import Advance, Fill
from winter_fleet.runner.node_steps.chunk_state import ChunkState
from winter_fleet.runner.settings_reader import RunnerSettingsReader
from winter_fleet.runner.status.view import RunnerStatusService
from winter_fleet.runner.store.internal.identity_store import RunnerIdentityStore
from winter_fleet.runner.stores import RunnerStores

_NOW = datetime(2026, 7, 13, 12, 0, 0, tzinfo=UTC)
_HANDLE = WorkerHandle(session_id="sess-a", pid=100, process_start_time="start-100", pgid=100)
_CHOICES = [("pass", "meets criteria"), ("fail", "does not")]


class _Hub(FakeHub):
    """A fake hub that wins every claim, answering each chunk's own envelope."""

    def claim_route(self, claim: ClaimRequest) -> RouteClaimOutcome:
        self.claim_outcome = claimed_outcome(
            claim.chunk_id, make_envelope(claim.chunk_id, "build", node_id="nd_build", choices=_CHOICES)
        )
        return super().claim_route(claim)


def _workspaces() -> WorkspaceRegistry:
    return WorkspaceRegistry(
        [
            WorkspaceEntry("ws_a", FakeProvider({"a1": "/root-a/a1", "a2": "/root-a/a2"}), spawn_root="/root-a"),
            WorkspaceEntry("ws_b", FakeProvider({"b1": "/root-b/b1", "b2": "/root-b/b2"}), spawn_root="/root-b"),
        ]
    )


def _store(tmp_path: Path) -> SqlAlchemyRunnerStore:
    return make_store(f"sqlite:///{tmp_path / 'runner.db'}")


def _bindings() -> tuple[BindingDeclaration, ...]:
    # Each binding's own `agents` is the runner's count here; the fill reads the runner's one count, never these.
    return (BindingDeclaration("pr_a", "ws_a"), BindingDeclaration("pr_b", "ws_b"))


def _ctx(
    store: SqlAlchemyRunnerStore,
    hub: FakeHub,
    bindings: tuple[BindingDeclaration, ...],
    *,
    agents: int = 2,
    workspaces: IWorkspaces | None = None,
    runner_id: str = FIXTURE_RUNNER_ID,
    harness: FakeHarness | None = None,
) -> LoopContext:
    return make_context(
        store,
        hub=hub,
        provider=FakeProvider({}),
        harness=harness or FakeHarness(handle=_HANDLE, verdict="pass"),
        probe=FakeProbe(),
        clock=FixedClock(_NOW),
        config=LoopConfig(runner_name="r1", runner_id=runner_id, bindings=bindings, agents=agents),
        workspaces=workspaces or _workspaces(),
    )


def _entry(chunk_id: str, project_id: str, position: int = 0) -> QueueEntry:
    return QueueEntry(chunk_id=chunk_id, graph_id="gr_1", position=position, project_id=project_id)


def _hold_open_lease(
    store: SqlAlchemyRunnerStore,
    chunk_id: str,
    *,
    workspace_id: str | None,
    project_id: str | None,
    environment_id: str = "a1",
    workdir: str = "/root-a/a1",
) -> None:
    store.record_mint(
        new_mint(
            NewLease(
                lease_id=f"lease_{chunk_id}",
                chunk_id=chunk_id,
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
                epoch=1,
                retries_max=2,
                created_at=_NOW,
            )
        )
    )
    store.record_binding(
        chunk_id=chunk_id,
        environment_id=environment_id,
        workdir=workdir,
        bound_at=_NOW,
        workspace_id=workspace_id,
        project_id=project_id,
    )


def _peeked_projects(hub: FakeHub) -> list[list[str] | None]:
    return [call.projects for call in hub.peek_queue_requests]


@pytest.mark.parametrize("pool_size", [1, 2])
def test_shared_workspace_multi_demand_keeps_other_project_eligible(tmp_path: Path, pool_size: int) -> None:
    store = _store(tmp_path)
    provider = FakeProvider({f"a{i}": f"/root-a/a{i}" for i in range(pool_size)})
    workspaces = WorkspaceRegistry([WorkspaceEntry("ws_a", provider, spawn_root="/root-a")])
    bindings = (BindingDeclaration("pr_a", "ws_a"), BindingDeclaration("pr_b", "ws_a"))
    hub = _Hub()
    hub.queue = [
        replace(_entry("ch_a", "pr_a", 0), environments_wanted=2),
        _entry("ch_b", "pr_b", 1),
    ]
    ctx = _ctx(store, hub, bindings, workspaces=workspaces)

    BindingFill(ctx).fill()

    assert [claim.chunk_id for claim in hub.claims] == (["ch_b"] if pool_size == 1 else ["ch_a"])
    assert len(store.bindings_for_chunk("ch_a")) == (0 if pool_size == 1 else 2)
    if pool_size == 1:
        assert _peeked_projects(hub) == [["pr_a", "pr_b"], ["pr_b"]]
        # A full pool stops without retrying the unsatisfied head indefinitely.
        BindingFill(ctx).fill()
        assert len(hub.claims) == 1
        assert len(hub.peek_queue_requests) == 2


def test_shared_workspace_large_request_retries_after_capacity_returns(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.record_binding(
        chunk_id="other", environment_id="a1", workdir="/root-a/a1", bound_at=_NOW, workspace_id="ws_a"
    )
    provider = FakeProvider({"a1": "/root-a/a1", "a2": "/root-a/a2"})
    workspaces = WorkspaceRegistry([WorkspaceEntry("ws_a", provider, spawn_root="/root-a")])
    bindings = (BindingDeclaration("pr_a", "ws_a"), BindingDeclaration("pr_b", "ws_a"))
    hub = _Hub()
    hub.queue = [
        replace(_entry("ch_a", "pr_a"), environments_wanted=2),
        _entry("ch_b", "pr_b", 1),
    ]
    ctx = _ctx(store, hub, bindings, agents=3, workspaces=workspaces)

    BindingFill(ctx).fill()
    assert [claim.chunk_id for claim in hub.claims] == ["ch_b"]
    store.record_release(chunk_id="other", environment_id="a1", released_at=_NOW)
    store.record_release(chunk_id="ch_b", environment_id="a2", released_at=_NOW)
    BindingFill(ctx).fill()
    assert [claim.chunk_id for claim in hub.claims] == ["ch_b", "ch_a"]
    assert len(store.bindings_for_chunk("ch_a")) == 2


@pytest.mark.parametrize("local_state", ["active", "tenure", "both"])
def test_fresh_fill_never_reclaims_a_chunk_still_held_locally(tmp_path: Path, local_state: str) -> None:
    store = _store(tmp_path)
    if local_state in ("active", "both"):
        _hold_open_lease(store, "ch_a", workspace_id="ws_a", project_id="pr_a")
        if local_state == "active":
            store.record_release(chunk_id="ch_a", environment_id="a1", released_at=_NOW)
    else:
        store.record_binding(
            chunk_id="ch_a",
            environment_id="a1",
            workdir="/root-a/a1",
            bound_at=_NOW,
            workspace_id="ws_a",
            project_id="pr_a",
        )
    hub = _Hub()
    hub.queue = [_entry("ch_a", "pr_a")]
    before = store.bindings_for_chunk("ch_a")

    # The hub offers the chunk after a detach following PULL, before local cleanup.
    BindingFill(_ctx(store, hub, _bindings())).fill()

    assert hub.claims == []
    assert store.bindings_for_chunk("ch_a") == before
    assert hub.peek_queue_calls == 1  # no repeated peek of the same unclaimable head


@pytest.mark.parametrize("strict", [False, True])
def test_fresh_fill_honors_queue_policy_when_snapshot_contains_locally_held_head(tmp_path: Path, strict: bool) -> None:
    store = _store(tmp_path)
    _hold_open_lease(store, "ch_a", workspace_id="ws_a", project_id="pr_a")
    hub = _Hub()
    hub.queue_responses = [[_entry("ch_a", "pr_a"), _entry("ch_b", "pr_b")], []]
    ctx = _ctx(store, hub, _bindings())
    BindingFill(replace(ctx, config=replace(ctx.config, queue_strict=strict))).fill()
    assert [claim.chunk_id for claim in hub.claims] == ([] if strict else ["ch_b"])
    assert {b.chunk_id for b in store.held_bindings()} == ({"ch_a"} if strict else {"ch_a", "ch_b"})


@pytest.mark.parametrize("strict", [False, True])
def test_fresh_fill_honors_queue_policy_for_pending_recovery_in_snapshot(tmp_path: Path, strict: bool) -> None:
    store = _store(tmp_path)
    record_binding_recovery_in_unit(
        store, BindingRecovery("ch_a", "lease_old", "route_old", 1, "ws_a", ("a1",), ()), recorded_at=_NOW
    )
    hub = _Hub()
    hub.queue_responses = [[_entry("ch_a", "pr_a"), _entry("ch_b", "pr_b")], []]
    ctx = _ctx(store, hub, _bindings())
    BindingFill(replace(ctx, config=replace(ctx.config, queue_strict=strict))).fill()
    assert [claim.chunk_id for claim in hub.claims] == ([] if strict else ["ch_b"])


def test_single_pending_recovery_peek_does_not_spin(tmp_path: Path) -> None:
    store = _store(tmp_path)
    record_binding_recovery_in_unit(
        store, BindingRecovery("ch_a", "lease_old", "route_old", 1, "ws_a", ("a1",), ()), recorded_at=_NOW
    )
    hub = _Hub()
    hub.queue = [_entry("ch_a", "pr_a")]
    BindingFill(_ctx(store, hub, _bindings())).fill()
    assert hub.peek_queue_calls == 1
    assert hub.claims == []


@pytest.mark.parametrize("demand", [2, 4])
@pytest.mark.parametrize("exhausted", [False, True])
def test_fill_uses_winter_provider_for_queue_demand(tmp_path: Path, demand: int, exhausted: bool) -> None:
    store = _store(tmp_path)
    pool = [f"e{i}" for i in range(demand - int(exhausted))]
    winter = FakeWinter()
    root = str(tmp_path / "workspace")
    provider = WinterWorkspaceProvider(root, env_pool=pool, spawn_root=root, winter=winter, git=FakeGit())
    hub = _Hub()
    hub.queue = [QueueEntry(chunk_id="ch_a", graph_id="gr_1", position=0, environments_wanted=demand)]
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = make_context(store, hub=hub, provider=provider, harness=harness, probe=FakeProbe())
    Fill(ctx).run()
    if exhausted:
        assert store.held_environment_ids() == []
        assert hub.claims == []
        assert harness.spawns == []
        assert winter.runs == []
        return
    assert set(store.held_environment_ids()) == set(pool)
    assert set(hub.claims[0].environment_ids) == set(pool)
    assert len(harness.spawns) == 1
    preamble = harness.spawns[0][1]
    assert preamble.workspace_root == root
    assert {env.environment_id for env in preamble.environments} == set(pool)
    assert {env.workdir for env in preamble.environments} == {str(Path(root) / env) for env in pool}


@pytest.mark.parametrize("outcome", ["accepted", "refused", "ambiguous"])
def test_incomplete_route_never_spawns_and_only_releases_after_hub_accepts(tmp_path: Path, outcome: str) -> None:
    store = _store(tmp_path)
    store.record_binding(
        chunk_id="ch_a",
        environment_id="a1",
        workdir="/root-a/a1",
        bound_at=_NOW,
        workspace_id="ws_a",
        project_id="pr_a",
    )

    class Hub(_Hub):
        def release(self, chunk_id: str, *, epoch: int, route_token: str | None, reason: str) -> bool:
            if outcome == "ambiguous":
                raise HubClientError("lost response")
            return outcome == "accepted"

    hub = Hub()
    hub.envelopes["ch_a"] = make_envelope("ch_a", "build", node_id="nd_build", choices=_CHOICES, epoch=2)
    hub.chunks["ch_a"] = ChunkState(
        chunk_id="ch_a",
        status=ChunkStatus.RUNNING,
        route_runner_id=FIXTURE_RUNNER_ID,
        route_workspace_id="ws_a",
        route_id="route_a",
        route_environment_ids=["a1", "a2"],
        environments_wanted=2,
        latest_epoch=2,
    )
    ctx = _ctx(store, hub, _bindings())
    Fill(ctx).run()
    Advance(ctx).run()
    assert store.list_active_leases() == []
    assert store.held_environment_ids() == ([] if outcome == "accepted" else ["a1"])


def test_incomplete_unclaimed_set_is_not_reclaimed(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.record_binding(
        chunk_id="ch_a",
        environment_id="a1",
        workdir="/root-a/a1",
        bound_at=_NOW,
        workspace_id="ws_a",
        project_id="pr_a",
    )
    hub = _Hub()
    hub.chunks["ch_a"] = ChunkState(chunk_id="ch_a", status=ChunkStatus.READY, environments_wanted=2)
    Fill(_ctx(store, hub, _bindings())).run()
    assert hub.claims == []
    assert store.held_environment_ids() == []


def test_unclaimed_set_spanning_workspaces_is_not_reclaimed(tmp_path: Path) -> None:
    store = _store(tmp_path)
    for environment_id, workspace_id in (("a1", "ws_a"), ("b1", "ws_b")):
        store.record_binding(
            chunk_id="ch_a",
            environment_id=environment_id,
            workdir=f"/{workspace_id}/{environment_id}",
            bound_at=_NOW,
            workspace_id=workspace_id,
            project_id="pr_a",
        )
    hub = _Hub()
    hub.chunks["ch_a"] = ChunkState(chunk_id="ch_a", status=ChunkStatus.READY, environments_wanted=2)
    Fill(_ctx(store, hub, _bindings())).run()
    assert hub.claims == []
    assert store.held_environment_ids() == []


def test_unknown_route_occupancy_holds_even_one_local_environment(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.record_binding(
        chunk_id="ch_a",
        environment_id="a1",
        workdir="/root-a/a1",
        bound_at=_NOW,
        workspace_id="ws_a",
        project_id="pr_a",
    )
    hub = _Hub()
    hub.chunks["ch_a"] = ChunkState(chunk_id="ch_a", status=ChunkStatus.RUNNING, route_runner_id=FIXTURE_RUNNER_ID)
    Fill(_ctx(store, hub, _bindings())).run()
    assert store.list_active_leases() == []
    assert store.held_environment_ids() == ["a1"]
    assert hub.releases == []


def test_interrupted_duplicate_only_route_is_not_adopted_after_restart(tmp_path: Path) -> None:
    path = tmp_path / "runner.db"
    store = make_store(f"sqlite:///{path}")
    for _ in range(2):
        store.record_binding(
            chunk_id="ch_a",
            environment_id="a1",
            workdir="/root-a/a1",
            bound_at=_NOW,
            workspace_id="ws_a",
            project_id="pr_a",
        )
    hub = _Hub()
    hub.chunks["ch_a"] = ChunkState(
        chunk_id="ch_a",
        status=ChunkStatus.RUNNING,
        route_runner_id=FIXTURE_RUNNER_ID,
        route_id="route_a",
        route_workspace_id="ws_a",
        route_environment_ids=["a1"],
        environments_wanted=1,
        latest_epoch=2,
    )
    hub.envelopes["ch_a"] = make_envelope("ch_a", "build", node_id="nd_build", choices=_CHOICES)
    reopened = make_store(f"sqlite:///{path}")
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = _ctx(reopened, hub, _bindings(), harness=harness)
    Fill(ctx).run()
    assert harness.spawns == []
    assert reopened.list_active_leases() == []
    assert len(reopened.bindings_for_chunk("ch_a")) == 2


@pytest.mark.parametrize("path", ["apply", "retry", "restart", "wake"])
def test_duplicate_only_route_blocks_continued_launch(tmp_path: Path, path: str) -> None:
    store = _store(tmp_path)
    _hold_open_lease(store, "ch_a", workspace_id="ws_a", project_id="pr_a")
    store.record_spawn(
        "lease_ch_a",
        pid=100,
        process_start_time="start-100",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
    )
    store.record_binding(
        chunk_id="ch_a",
        environment_id="a1",
        workdir="/root-a/a1",
        bound_at=_NOW,
        workspace_id="ws_a",
        project_id="pr_a",
    )
    hub = _Hub()
    hub.chunks["ch_a"] = ChunkState(
        chunk_id="ch_a",
        status=ChunkStatus.RUNNING,
        route_runner_id=FIXTURE_RUNNER_ID,
        route_id="route_a",
        route_workspace_id="ws_a",
        route_environment_ids=["a1"],
        environments_wanted=1,
        latest_epoch=1,
    )
    hub.envelopes["ch_a"] = make_envelope("ch_a", "build", node_id="nd_build", choices=_CHOICES)
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    ctx = _ctx(store, hub, _bindings(), harness=harness)
    lease = store.latest_lease_for_chunk("ch_a")
    assert lease is not None
    bindings = store.bindings_for_chunk("ch_a")
    if path == "apply":
        HeldChunk(ctx, "ch_a").apply(
            ApplyOutcome.NEXT, make_envelope("ch_a", "build", node_id="nd_build", choices=_CHOICES), bindings
        )
    elif path == "retry":
        Attempt(ctx, lease).requeue()
    elif path == "restart":
        Attempt(ctx, lease).reenter()
    else:
        DormantSession(ctx, lease).resume_on_unmet_produces("resume", bindings)
    assert harness.spawns == [] and harness.resumed_identity == []
    latest = store.latest_lease_for_chunk("ch_a")
    assert latest is not None and latest.lease_id == lease.lease_id
    assert len(store.bindings_for_chunk("ch_a")) == 2


def test_incomplete_binding_cleanup_waits_for_workspace_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = _store(tmp_path)
    store.record_binding(
        chunk_id="ch_a",
        environment_id="a1",
        workdir="/root-a/a1",
        bound_at=_NOW,
        workspace_id="ws_a",
        project_id="pr_a",
    )
    hub = _Hub()
    hub.chunks["ch_a"] = ChunkState(chunk_id="ch_a", status=ChunkStatus.READY, environments_wanted=2)
    ctx = _ctx(store, hub, _bindings())

    @contextmanager
    def busy(_workspace_id: str):
        yield False

    with monkeypatch.context() as patch:
        patch.setattr(ctx.workspaces, "try_acquisition_lock", busy)
        Fill(ctx).run()
        assert store.held_environment_ids() == ["a1"]
    Fill(ctx).run()
    assert store.held_environment_ids() == []


def test_requeued_nonrunning_mismatched_route_is_held_on_hub_refusal(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.record_binding(
        chunk_id="ch_a",
        environment_id="a1",
        workdir="/root-a/a1",
        bound_at=_NOW,
        workspace_id="ws_a",
        project_id="pr_a",
    )
    record_requeue_in_unit(store, chunk_id="ch_a", at=_NOW)
    hub = _Hub()
    hub.release_refused.add("ch_a")
    hub.envelopes["ch_a"] = make_envelope("ch_a", "build", node_id="nd_build", choices=_CHOICES)
    hub.chunks["ch_a"] = ChunkState(
        chunk_id="ch_a",
        status=ChunkStatus.NEEDS_HUMAN,
        route_runner_id=FIXTURE_RUNNER_ID,
        route_id="route_a",
        route_workspace_id="ws_a",
        route_environment_ids=["a1", "a2"],
        environments_wanted=2,
    )
    Fill(_ctx(store, hub, _bindings())).run()
    assert len(hub.releases) == 1
    assert store.list_active_leases() == []
    assert store.held_environment_ids() == ["a1"]


def test_incomplete_route_blocks_apply_continuation(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.record_binding(
        chunk_id="ch_a",
        environment_id="a1",
        workdir="/root-a/a1",
        bound_at=_NOW,
        workspace_id="ws_a",
        project_id="pr_a",
    )
    hub = _Hub()
    hub.chunks["ch_a"] = ChunkState(
        chunk_id="ch_a",
        status=ChunkStatus.RUNNING,
        route_runner_id=FIXTURE_RUNNER_ID,
        route_workspace_id="ws_a",
        route_environment_ids=["a1", "a2"],
    )
    ctx = _ctx(store, hub, _bindings())
    HeldChunk(ctx, "ch_a").apply(
        ApplyOutcome.NEXT,
        make_envelope("ch_a", "build", node_id="nd_build", choices=_CHOICES),
        store.bindings_for_chunk("ch_a"),
    )
    assert store.list_active_leases() == []


@pytest.mark.parametrize("path", ["retry", "restart", "wake"])
def test_incomplete_route_blocks_attempt_and_dormant_launches(tmp_path: Path, path: str) -> None:
    store = _store(tmp_path)
    _hold_open_lease(store, "ch_a", workspace_id="ws_a", project_id="pr_a")
    hub = _Hub()
    hub.chunks["ch_a"] = ChunkState(
        chunk_id="ch_a",
        status=ChunkStatus.RUNNING,
        route_runner_id=FIXTURE_RUNNER_ID,
        route_workspace_id="ws_a",
        route_environment_ids=["a1", "a2"],
    )
    ctx = _ctx(store, hub, _bindings())
    lease = store.latest_lease_for_chunk("ch_a")
    assert lease is not None
    if path == "retry":
        Attempt(ctx, lease).requeue()
    elif path == "restart":
        Attempt(ctx, lease).reenter()
    else:
        harness = FakeHarness(handle=_HANDLE, verdict="pass")
        assert (
            DormantSession(ctx, lease)._wake(  # pyright: ignore[reportPrivateUsage]
                "resume", store.bindings_for_chunk("ch_a"), harness=harness
            )
            is None
        )
        assert harness.spawns == [] and harness.resumed_identity == []
    latest = store.latest_lease_for_chunk("ch_a")
    assert latest is not None and latest.lease_id == lease.lease_id
    assert hub.get_envelope_calls == []


def test_requeued_incomplete_route_does_not_disturb_open_takeover(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.record_binding(
        chunk_id="ch_a",
        environment_id="a1",
        workdir="/root-a/a1",
        bound_at=_NOW,
        workspace_id="ws_a",
        project_id="pr_a",
    )
    record_requeue_in_unit(store, chunk_id="ch_a", at=_NOW)
    record_takeover_in_unit(
        store,
        takeover_id="tko_1",
        chunk_id="ch_a",
        lease_id=None,
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess"),
        workdir="/root-a/a1",
        fence_epoch=None,
        opened_at=_NOW,
    )
    hub = _Hub()
    hub.chunks["ch_a"] = ChunkState(
        chunk_id="ch_a",
        status=ChunkStatus.NEEDS_HUMAN,
        route_runner_id=FIXTURE_RUNNER_ID,
        route_id="route_a",
        route_workspace_id="ws_a",
        route_environment_ids=["a1", "a2"],
    )
    Fill(_ctx(store, hub, _bindings())).run()
    assert hub.releases == []
    assert store.held_environment_ids() == ["a1"]


class _StaleHintProvider(FakeProvider):
    """Lists a pool the pool-held read shows free, yet refuses every acquisition — the hint run ahead of the truth."""

    def acquire(
        self, chunk_id: str, count: int, held_ids: list[str], targets: Sequence[WorktreeTarget] = ()
    ) -> list[AcquiredEnvironment]:
        raise WorkspaceAcquisitionError("no environment free")


def test_the_hubs_queue_order_alone_picks_the_project_each_free_agent_works(tmp_path: Path) -> None:
    store = _store(tmp_path)
    hub = _Hub()
    hub.queue_responses = [[_entry("ch_w1", "pr_b")], [_entry("ch_d1", "pr_a")], [_entry("ch_d2", "pr_a")]]

    Fill(_ctx(store, hub, _bindings(), agents=2)).run()

    assert _peeked_projects(hub) == [["pr_a", "pr_b"], ["pr_a", "pr_b"]]
    assert [(c.chunk_id, c.workspace_id) for c in hub.claims] == [("ch_w1", "ws_b"), ("ch_d1", "ws_a")]
    held = {b.chunk_id: (b.workspace_id, b.project_id, b.workdir) for b in store.held_bindings()}
    assert held == {"ch_w1": ("ws_b", "pr_b", "/root-b/b1"), "ch_d1": ("ws_a", "pr_a", "/root-a/a1")}


def test_open_leases_are_counted_against_the_one_runner_count(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _hold_open_lease(store, "ch_running", workspace_id="ws_a", project_id="pr_a")
    hub = _Hub()
    hub.queue = [_entry("ch_b", "pr_b")]

    Fill(_ctx(store, hub, _bindings(), agents=1)).run()
    assert hub.peek_queue_requests == [] and hub.claims == []

    Fill(_ctx(store, hub, _bindings(), agents=2)).run()
    assert _peeked_projects(hub) == [["pr_a", "pr_b"]]
    assert [c.chunk_id for c in hub.claims] == ["ch_b"]


def test_live_capacity_reduction_keeps_existing_holds_and_resumes_claiming(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = f"sqlite:///{tmp_path / 'runner.db'}"
    write_minimal_host(tmp_path, top=f'db_url = "{url}"', runner="agents = 3\n")
    host = load_host_config(tmp_path)
    store = make_store(url, TEST_RUNNER_ID)
    seal_runner_token(tmp_path, url, TEST_RUNNER_ID, "test-token")
    RunnerIdentityStore(store.connections).record_runner_identity(
        RunnerIdentity(TEST_RUNNER_ID, host.runners[0].name, _NOW)
    )
    ready, halted = seed_runners(host, clock=SystemClock())
    assert not halted
    graph = build_host_process(host, ready)
    runner = host_runners(graph)[0]
    stepper = stepper_of(runner)
    reader = runner_child(runner).resolver.get(RunnerSettingsReader | None)
    assert reader is not None
    hub = _Hub(default_runner_id=TEST_RUNNER_ID)
    hub.queue = [_entry("ch_new", "pr_b")]
    _hold_open_lease(store, "ch_running", workspace_id="ws_a", project_id="pr_a")
    try:
        old = stepper._context()  # pyright: ignore[reportPrivateUsage]
        settings = runner_get(runner, RunnerStores).settings
        with runner_settings_unit(settings) as tx:
            settings.write(
                Change("edit", sets={"agents": 1}),
                if_match=settings.snapshot().revision,
                validate=reader.validate,
                door="api",
                actor="test",
                transaction=tx,
            )
        reduced = stepper._context()  # pyright: ignore[reportPrivateUsage]
        assert old.config.agents == 3
        ctx = _ctx(store, hub, _bindings(), agents=reduced.config.agents, runner_id=TEST_RUNNER_ID)
        Fill(ctx).run()
        assert not hub.claims and not hub.peek_queue_requests
        assert [row.chunk_id for row in store.held_bindings()] == ["ch_running"]
        with runner_settings_unit(settings) as tx:
            settings.write(
                Change("edit", sets={"agents": 2}),
                if_match=settings.snapshot().revision,
                validate=reader.validate,
                door="api",
                actor="test",
                transaction=tx,
            )
        increased = stepper._context()  # pyright: ignore[reportPrivateUsage]
        Fill(replace(ctx, config=replace(ctx.config, agents=increased.config.agents))).run()
        assert [claim.chunk_id for claim in hub.claims] == ["ch_new"]
        assert {row.chunk_id for row in store.held_bindings()} == {"ch_running", "ch_new"}
    finally:
        stepper.close()
        graph.close()


def test_live_budget_edit_gates_claims_at_the_next_snapshot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    url = f"sqlite:///{tmp_path / 'runner.db'}"
    write_minimal_host(tmp_path, top=f'db_url = "{url}"', runner="agents = 1\n")
    host = load_host_config(tmp_path)
    store = make_store(url, TEST_RUNNER_ID)
    seal_runner_token(tmp_path, url, TEST_RUNNER_ID, "test-token")
    RunnerIdentityStore(store.connections).record_runner_identity(
        RunnerIdentity(TEST_RUNNER_ID, host.runners[0].name, _NOW)
    )
    ready, halted = seed_runners(host, clock=SystemClock())
    assert not halted
    graph = build_host_process(host, ready)
    runner = host_runners(graph)[0]
    reader = runner_child(runner).resolver.get(RunnerSettingsReader | None)
    assert reader is not None
    stepper = stepper_of(runner)
    hub = _Hub(default_runner_id=TEST_RUNNER_ID)
    hub.queue = [_entry("ch_new", "pr_b")]
    record_usage(
        store,
        lease_id="lease_old",
        chunk_id="ch_old",
        node_id="nd_build",
        epoch=1,
        generation=1,
        sample=UsageSample("spawn", "model", 0, 0, 0, 0, 7.0),
        recorded_at=_NOW,
    )
    try:
        before = stepper._context()  # pyright: ignore[reportPrivateUsage]
        settings = runner_get(runner, RunnerStores).settings
        with runner_settings_unit(settings) as tx:
            settings.write(
                Change("edit", sets={"throttle.budget.usd": 5, "throttle.budget.window_hours": 12}),
                if_match=settings.snapshot().revision,
                validate=reader.validate,
                door="api",
                actor="test",
                transaction=tx,
            )
        after = stepper._context()  # pyright: ignore[reportPrivateUsage]
        ctx = _ctx(store, hub, _bindings(), agents=1, runner_id=TEST_RUNNER_ID)
        Fill(replace(ctx, config=replace(ctx.config, throttle=after.config.throttle))).run()
        assert not hub.peek_queue_requests and not hub.claims
        Fill(replace(ctx, config=replace(ctx.config, throttle=before.config.throttle))).run()
        assert [claim.chunk_id for claim in hub.claims] == ["ch_new"]
    finally:
        stepper.close()
        graph.close()


@pytest.mark.parametrize("during_tick", [False, True])
def test_stepper_live_budget_and_queue_policy_survive_hub_outage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, during_tick: bool
) -> None:
    """The actual pass snapshot drives FILL, including an edit while that pass is in progress."""
    url = f"sqlite:///{tmp_path / 'runner.db'}"
    write_minimal_host(
        tmp_path,
        top=f'db_url = "{url}"',
        projects='[{project = "pr_a", workspace = "workspace-local"}]',
    )
    host = load_host_config(tmp_path)
    store = make_store(url, TEST_RUNNER_ID)
    seal_runner_token(tmp_path, url, TEST_RUNNER_ID, "test-token")
    RunnerIdentityStore(store.connections).record_runner_identity(
        RunnerIdentity(TEST_RUNNER_ID, host.runners[0].name, _NOW)
    )
    ready, halted = seed_runners(host, clock=SystemClock())
    assert not halted
    graph = build_host_process(host, ready)
    runner = host_runners(graph)[0]
    reader = runner_child(runner).resolver.get(RunnerSettingsReader | None)
    assert reader is not None
    settings = runner_get(runner, RunnerStores).settings

    class Hub(_Hub):
        offline = False
        outages = 0

        def peek_queue(self, *args: Any, **kwargs: Any) -> list[QueueEntry]:
            if self.offline:
                self.outages += 1
                raise HubClientError("offline")
            return super().peek_queue(*args, **kwargs)

    hub = Hub(default_runner_id=TEST_RUNNER_ID)
    workspaces = WorkspaceRegistry(
        [WorkspaceEntry("workspace-local", FakeProvider({"a1": "/root-a/a1"}), spawn_root="/root-a")]
    )
    fake = _ctx(
        store, hub, (BindingDeclaration("pr_a", "workspace-local"),), workspaces=workspaces, runner_id=TEST_RUNNER_ID
    )
    record_usage(
        store,
        lease_id="lease_old",
        chunk_id="ch_old",
        node_id="nd_build",
        epoch=1,
        generation=1,
        sample=UsageSample("spawn", "model", 0, 0, 0, 0, 7.0),
        recorded_at=_NOW,
    )

    def edit(values: dict[str, object]) -> None:
        with runner_settings_unit(settings) as tx:
            settings.write(
                Change("edit", sets=values),
                if_match=settings.snapshot().revision,
                validate=reader.validate,
                door="api",
                actor="test",
                transaction=tx,
            )

    calls = 0

    def fill(ctx: LoopContext) -> None:
        nonlocal calls
        calls += 1
        Fill(replace(fake, config=ctx.config)).run()
        if calls == 1 and during_tick:
            edit({"throttle.budget.usd": 5, "throttle.budget.window_hours": 12, "queue.strict": True})
            Fill(replace(fake, config=ctx.config)).run()

    monkeypatch.setattr(loop_wiring, "tick", fill)
    stepper = stepper_of(runner)
    try:
        assert stepper.request().outcome is SweepPassOutcome.COMPLETED
        initial_peeks = 2 if during_tick else 1
        assert len(hub.peek_queue_requests) == initial_peeks
        if not during_tick:
            edit({"throttle.budget.usd": 5, "throttle.budget.window_hours": 12, "queue.strict": True})
        assert stepper.request().outcome is SweepPassOutcome.COMPLETED
        assert len(hub.peek_queue_requests) == initial_peeks  # budget blocks the next pass
        edit({"throttle.budget.usd": 10})
        hub.offline = True
        assert stepper.request().outcome is SweepPassOutcome.COMPLETED
        assert hub.outages == 1
        assert len(hub.peek_queue_requests) == initial_peeks
        hub.offline = False
        assert stepper.request().outcome is SweepPassOutcome.COMPLETED
        assert len(hub.peek_queue_requests) == initial_peeks + 1
        assert all(request.policy.value == "pass-over" for request in hub.peek_queue_requests[:-1])
        assert hub.peek_queue_requests[-1].policy.value == "hold"
    finally:
        stepper.close()
        graph.close()


def test_a_held_row_of_unknown_workspace_counts_against_the_runner_count(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _hold_open_lease(store, "ch_running", workspace_id=None, project_id=None)
    hub = _Hub()
    hub.queue = [_entry("ch_a2", "pr_a", 0), _entry("ch_b", "pr_b", 1)]

    Fill(_ctx(store, hub, _bindings(), agents=1)).run()

    assert hub.peek_queue_requests == [] and hub.claims == []


def test_a_workspace_with_no_free_environment_is_left_out_of_the_peek(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _hold_open_lease(store, "ch_b1", workspace_id="ws_b", project_id="pr_b", environment_id="b1", workdir="/root-b/b1")
    _hold_open_lease(store, "ch_b2", workspace_id="ws_b", project_id="pr_b", environment_id="b2", workdir="/root-b/b2")
    hub = _Hub()
    hub.queue = [_entry("ch_a", "pr_a")]

    Fill(_ctx(store, hub, _bindings(), agents=3)).run()

    assert _peeked_projects(hub) == [["pr_a"]]
    assert [(c.chunk_id, c.workspace_id) for c in hub.claims] == [("ch_a", "ws_a")]


def test_no_workspace_with_a_free_environment_sends_no_peek(tmp_path: Path) -> None:
    store = _store(tmp_path)
    for env in ("a1", "a2"):
        _hold_open_lease(
            store, f"ch_{env}", workspace_id="ws_a", project_id="pr_a", environment_id=env, workdir=f"/root-a/{env}"
        )
    for env in ("b1", "b2"):
        _hold_open_lease(
            store, f"ch_{env}", workspace_id="ws_b", project_id="pr_b", environment_id=env, workdir=f"/root-b/{env}"
        )
    hub = _Hub()
    hub.queue = [_entry("ch_a", "pr_a")]

    Fill(_ctx(store, hub, _bindings(), agents=9)).run()

    assert hub.peek_queue_requests == [] and hub.claims == []


def test_a_workspace_found_out_of_environments_at_acquisition_is_dropped_for_the_rest_of_the_tick(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    workspaces = WorkspaceRegistry(
        [
            WorkspaceEntry("ws_a", FakeProvider({"a1": "/root-a/a1"}), spawn_root="/root-a"),
            WorkspaceEntry("ws_b", _StaleHintProvider({"b1": "/root-b/b1"}), spawn_root="/root-b"),
        ]
    )
    hub = _Hub()
    hub.queue_responses = [[_entry("ch_w1", "pr_b")], [_entry("ch_d1", "pr_a")]]

    Fill(_ctx(store, hub, _bindings(), agents=2, workspaces=workspaces)).run()

    assert _peeked_projects(hub) == [["pr_a", "pr_b"], ["pr_a"]]
    assert [(c.chunk_id, c.workspace_id) for c in hub.claims] == [("ch_d1", "ws_a")]


def test_an_entry_outside_the_named_projects_from_an_unfiltered_hub_ends_the_fill(tmp_path: Path) -> None:
    store = _store(tmp_path)
    hub = _Hub()
    hub.narrows_peek = False  # a hub too old to honor `projects` answers any served project's head
    hub.queue = [_entry("ch_x", "pr_other")]

    Fill(_ctx(store, hub, _bindings(), agents=2)).run()

    assert _peeked_projects(hub) == [["pr_a", "pr_b"]]
    assert hub.claims == []


def test_two_bindings_resolving_to_one_project_claim_nothing_and_status_names_both(tmp_path: Path) -> None:
    store = _store(tmp_path)
    bindings = (BindingDeclaration("pr_a", "ws_a"), BindingDeclaration("alpha", "ws_b"))
    hub = _Hub()
    hub.queue = [_entry("ch_a", "pr_a")]

    ctx = _ctx(store, hub, bindings)
    record_served_answer(
        store,
        [
            ServedProject("pr_a", project_id="pr_a", slug="alpha"),
            ServedProject("alpha", project_id="pr_a", slug="alpha"),
        ],
        at=_NOW,
    )

    Fill(ctx).run()

    assert hub.peek_queue_requests == [] and hub.claims == []
    status = RunnerStatusService(
        FixedClock(_NOW),
        pause=store,
        daemon_liveness=store,
        lease_record=store,
        outbound=store,
        environments=store,
        asks=store,
        takeover=store,
        escalations=store,
        identity=registered_identity(),
        served_projects=store,
        runner_name="r1",
        home_workspace=lambda: "ws_a",
        settings=fixed_status_settings(bindings=bindings),
        hub_url="http://hub",
        harnesses=HarnessRegistry(
            {CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=FakeHarness(handle=_HANDLE, verdict=None))}
        ),
        workspaces=_workspaces(),
    )
    summary = status.summary()
    assert summary.routing_conflicts == (RoutingConflict(project_id="pr_a", entries=("pr_a", "alpha")),)
    assert [(b.project, b.project_id, b.workspace_id) for b in summary.capacities.bindings] == [
        ("pr_a", "pr_a", "ws_a"),
        ("alpha", "pr_a", "ws_b"),
    ]


def test_status_counts_capacity_across_every_bound_workspace(tmp_path: Path) -> None:
    store = _store(tmp_path)
    hub = _Hub()
    hub.queue_responses = [[_entry("ch_a", "pr_a")], [_entry("ch_b", "pr_b")]]
    Fill(_ctx(store, hub, _bindings(), agents=2)).run()
    status = RunnerStatusService(
        FixedClock(_NOW),
        pause=store,
        daemon_liveness=store,
        lease_record=store,
        outbound=store,
        environments=store,
        asks=store,
        takeover=store,
        escalations=store,
        identity=registered_identity(),
        served_projects=store,
        runner_name="r1",
        home_workspace=lambda: "ws_a",
        settings=fixed_status_settings(bindings=_bindings(), agents=2),
        hub_url="http://hub",
        harnesses=HarnessRegistry(
            {CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=FakeHarness(handle=_HANDLE, verdict=None))}
        ),
        workspaces=_workspaces(),
    )

    capacities = status.summary().capacities
    assert (capacities.used, capacities.agents, capacities.free) == (2, 2, 0)
    assert [(b.project, b.agents, b.used, b.free) for b in capacities.bindings] == [
        ("pr_a", 2, 1, 0),
        ("pr_b", 2, 1, 0),
    ]
