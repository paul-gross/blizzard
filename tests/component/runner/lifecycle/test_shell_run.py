"""An admitted shell visit over real held rows, worktrees, supervisor and outbound FIFO."""

from __future__ import annotations

import subprocess
import time
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from threading import Event

import httpx2
import pytest
from structlog.testing import capture_logs

from tests.support.child_launch import inspection as default_inspection
from tests.support.child_launch import workspace_launch
from tests.support.loop_roots import stepper_of
from tests.support.runner_fakes import (
    FIXTURE_RUNNER_ID,
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    loop_graph,
    make_context,
    make_envelope,
    make_store,
)
from tests.support.runner_units import transactions_over
from tests.support.shell_fixture import admit_shell
from winter_fleet.foundation.check_report import Report
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.clock import FixedClock, ManualMonotonicClock
from winter_fleet.foundation.fact_kinds import LEASE_MINTED
from winter_fleet.runner import host_records_live
from winter_fleet.runner.config import HostWorkspace, RunnerConfig
from winter_fleet.runner.environments.checks import CheckTarget, ICheckInspection
from winter_fleet.runner.environments.factory import check_inspection
from winter_fleet.runner.environments.provider import WorktreeTarget
from winter_fleet.runner.environments.workspaces import HostWorkspaces
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.host_records_live import build_workspaces
from winter_fleet.runner.hub.check_plan import Candidate, Plan, PlanRequest
from winter_fleet.runner.hub.chunk_status_cache import MemoizingChunkViewCache
from winter_fleet.runner.hub.client import CheckPlanRefused, HubClientError
from winter_fleet.runner.hub.internal.http_hub import HttpHubClient
from winter_fleet.runner.hub.outbound import buffered_completion
from winter_fleet.runner.hub.outbound_buffer import COMPLETION_KIND
from winter_fleet.runner.leases.activity import LocalLeaseService
from winter_fleet.runner.leases.closure import SHELL_QUARANTINED
from winter_fleet.runner.leases.model import Lease, NewLease, NewMint
from winter_fleet.runner.lifecycle.advance import AdvanceSweep
from winter_fleet.runner.lifecycle.drain import OutboundDrain
from winter_fleet.runner.lifecycle.shell_run import advance_shell, cancel_shell, drain_shell
from winter_fleet.runner.loop.context import LoopContext
from winter_fleet.runner.node_steps.chunk_state import ChunkState
from winter_fleet.runner.process.check_supervisor import CheckSupervisor
from winter_fleet.runner.process.check_tail import CapturedExit
from winter_fleet.runner.process.child_env import AllowlistedEnv
from winter_fleet.runner.process.internal.worker_scratch_dirs import WorkerScratchDirs


def _origin(name: str) -> str:
    return f"https://forge.example/org/{name}.git"


def _check(slug: str, command: str, repo: str | None = None, policy: str = "always") -> Candidate:
    target = WorktreeTarget(f"id-{repo}", repo, "org", repo, "main", True) if repo else None
    return Candidate(slug, command, policy, target, (_origin(repo),) if repo else (), repo)


class _Hub(FakeHub):
    def __init__(self, plan: Plan) -> None:
        super().__init__()
        self.check_plans["ch"] = plan
        self.chunks["ch"] = ChunkState(
            "ch",
            ChunkStatus.RUNNING,
            FIXTURE_RUNNER_ID,
            "route",
            ["primary", "other"],
            "ws1",
            latest_epoch=1,
            project_id="project",
        )


class _Provider(FakeProvider):
    def __init__(self, root: Path, *, inspection: ICheckInspection | None = None) -> None:
        super().__init__(
            {"other": str(root / "other"), "primary": str(root)},
            repos={"primary": [(name, _origin(name)) for name in ("clean", "dirty", "always")]},
            spawn_root=str(root / "other"),
            inspection=inspection or default_inspection(),
        )
        self.inspections: list[str] = []
        self.deadlines: list[int] = []

    def changed(self, environment_id: str, target: CheckTarget) -> bool:
        self.inspections.append(target.worktree.repo)
        return super().changed(environment_id, target)

    def run_check(
        self,
        environment_id: str,
        target: CheckTarget | None,
        command: str,
        timeout_seconds: int,
        cancel: Event,
        supervisor: CheckSupervisor,
    ) -> CapturedExit:
        self.deadlines.append(timeout_seconds)
        return super().run_check(environment_id, target, command, timeout_seconds, cancel, supervisor)


def _repo(root: Path, name: str, *, base: bool = True) -> None:
    path = root / name
    path.mkdir()

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=path, capture_output=True, check=True)

    git("init", "-b", "main")
    git("remote", "add", "origin", _origin(name))
    git("-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "--allow-empty", "-m", "base")
    if base:
        git("update-ref", "refs/remotes/origin/main", "HEAD")


def _attempt(root: Path, hub: _Hub, provider: _Provider, *, retries: int = 0) -> tuple[LoopContext, Lease]:
    store = make_store("sqlite://")
    ctx = make_context(
        store,
        hub=hub,
        provider=provider,
        probe=FakeProbe(),
        harness=FakeHarness(handle=WorkerHandle("unused", 1, "1", 1), verdict=None),
        worker_scratch=WorkerScratchDirs(str(root / "scratch")),
    )
    now = ctx.clock.now()
    for env, workdir in provider.environment_workdirs().items():
        store.record_binding(
            chunk_id="ch", environment_id=env, workdir=workdir, bound_at=now, workspace_id="ws1", project_id="project"
        )
    store.set_route_token("ch", token="route-secret", at=now)
    mint = NewLease("lease_abc123", "ch", "graph", "node", "Checks", 1, retries, now)
    seq = store.record_mint(NewMint(mint, None, LEASE_MINTED, "{}", shell=True, shell_route_id="route"))
    lease = store.active_lease(mint.lease_id)
    assert lease is not None
    _advance(ctx, lease)
    assert hub.check_plan_calls == []
    admit_shell(store, store, store, seq, mint.lease_id, at=now)
    return ctx, lease


def _advance(ctx: LoopContext, lease: Lease) -> None:
    advance_shell(ctx, lease, ctx.stores.lease_record.shell_attempts([lease.lease_id])[lease.lease_id])


def _drive(ctx: LoopContext, lease: Lease) -> None:
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        AdvanceSweep(ctx).run()
        if ctx.stores.lease_record.shell_phase(lease.lease_id) in ("submitted", "closed"):
            return
        time.sleep(0.01)
    cancel_shell(ctx, lease)
    pytest.fail("shell visit did not settle")


def _report(ctx: LoopContext, lease: Lease) -> Report:
    _drive(ctx, lease)
    _advance(ctx, lease)
    [fact] = ctx.stores.outbound.pending_outbound()
    assert fact.kind == COMPLETION_KIND
    assert ctx.stores.lease_record.shell_phase(lease.lease_id) == "submitted"
    completion = buffered_completion(fact)
    assert (completion.lease_id, completion.epoch, completion.from_node_id) == (lease.lease_id, 1, "node")
    assert completion.route_token == "route-secret"
    assert completion.check_results == [] and completion.decision_id is None
    [asset] = completion.artifacts
    assert asset.name == "check-report" and not asset.attached and asset.content
    report = Report.model_validate_json(asset.content)
    assert completion.choice == report.outcome
    return report


def test_snapshot_precedes_all_commands_and_uses_route_primary(tmp_path: Path) -> None:
    _repo(tmp_path, "clean")
    _repo(tmp_path, "dirty")
    _repo(tmp_path, "always", base=False)
    edit = tmp_path / "dirty" / "agent"
    edit.write_text("preserved")
    plan = (
        _check("lint", "printf override; exit 7", "always"),
        _check("lint", "cat agent", "dirty", "changed"),
        _check("lint", "touch clean/generated; printf workspace"),
        _check("test", "exit 22", "clean", "changed"),
        _check("test", "printf later", "dirty", "changed"),
    )
    hub, provider = _Hub(Plan("project", plan, 600)), _Provider(tmp_path)
    ctx, lease = _attempt(tmp_path, hub, provider)
    report = _report(ctx, lease)
    assert hub.check_plan_calls == [("ch", PlanRequest("route-secret", lease.lease_id, 1, "node"))]
    assert provider.inspections == ["dirty", "clean"]
    assert provider.deadlines == [600] * 4
    assert (tmp_path / "clean" / "generated").exists()
    assert [r.stdout.text for r in report.results] == ["override", "preserved", "workspace", "later"]
    assert [r.repository_name for r in report.results] == ["always", "dirty", None, "dirty"]
    assert report.summary == "3/4 checks passed" and report.outcome == "fail"


@pytest.mark.parametrize("marked", [False, True])
def test_a_command_sees_the_fleet_mark_and_no_hub_address_only_with_the_flag_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, marked: bool
) -> None:
    for name in ("WH_URL", "WH_TENANT", "KEPT"):
        monkeypatch.setenv(name, "stated")
    show = "printf '%s ' ${WR_FLEET:-none} ${WH_URL:-none} ${WH_TENANT:-none} ${WH_TOKEN:-none} ${KEPT:-none}"
    launch = replace(workspace_launch(), env=AllowlistedEnv.of(("WH_URL", "WH_TENANT", "KEPT")).tool())
    provider = _Provider(tmp_path, inspection=check_inspection(launch))
    ctx, lease = _attempt(tmp_path, _Hub(Plan("project", (_check("show", show),), 60)), provider)
    ctx.flags.apply_fleet_answer({"agent-access": marked})

    (shown,) = _report(ctx, lease).results

    seen = ["1", "none", "none", "none", "stated"] if marked else ["none", "stated", "stated", "none", "stated"]
    assert shown.stdout.text.split() == seen


@pytest.mark.parametrize("filtered", [False, True])
def test_empty_success_without_supervisor(tmp_path: Path, filtered: bool) -> None:
    _repo(tmp_path, "clean")
    plan = (_check("test", "exit 1", "clean", "changed"),) if filtered else ()
    hub, provider = _Hub(Plan("project", plan, 600)), _Provider(tmp_path)
    ctx, lease = _attempt(tmp_path, hub, provider)
    assert _report(ctx, lease) == Report.from_results([])
    assert (
        not provider.deadlines
        and ctx.stores.lease_record.shell_attempts([lease.lease_id])[lease.lease_id].supervisor is None
    )


def test_timeout_continues_and_discards_both_prefixes(tmp_path: Path) -> None:
    plan = (
        replace(_check("slow", "sleep 20"), timeout_seconds=1),
        _check("next", "printf 'discard-out%09000dEND' 1; printf 'discard-err%09000dERR' 2 >&2"),
    )
    hub, provider = _Hub(Plan("project", plan, 10)), _Provider(tmp_path)
    ctx, lease = _attempt(tmp_path, hub, provider)
    with capture_logs() as logs:
        report = _report(ctx, lease)
    first, second = report.results
    assert provider.deadlines == [1, 10] and first.timed_out and first.exit_code is None
    assert second.stdout.truncated and second.stdout.text.endswith("END")
    assert second.stderr.truncated and second.stderr.text.endswith("ERR")
    assert "discard-" not in str(logs) + str(ctx.stores.outbound.pending_outbound()) + report.model_dump_json()


@pytest.mark.parametrize("status", [ChunkStatus.RUNNING, ChunkStatus.PAUSED, ChunkStatus.STOPPED])
def test_reassignment_pause_or_stop_cancels_active_command_and_remaining_launches(
    tmp_path: Path, status: ChunkStatus
) -> None:
    plan = (_check("one", "touch started; sleep 20"), _check("two", "touch unexpected"))
    hub, provider = _Hub(Plan("project", plan, 600)), _Provider(tmp_path)
    ctx, lease = _attempt(tmp_path, hub, provider)
    _start(ctx, lease, tmp_path / "started")
    worker = ctx.shell_runs.active[lease.lease_id]
    current = hub.chunks["ch"]
    hub.chunks["ch"] = (
        replace(current, route_runner_id="elsewhere")
        if status == ChunkStatus.RUNNING
        else replace(current, status=status)
    )
    ctx.chunk_views.invalidate("ch")
    _advance(ctx, lease)
    assert worker.cancel.is_set() and worker.done.wait(9)
    assert cancel_shell(ctx, lease)
    assert not (tmp_path / "unexpected").exists()
    assert provider.deadlines == [600] and not ctx.stores.outbound.pending_submission_lease_ids()


def _start(ctx: LoopContext, lease: Lease, started: Path) -> None:
    deadline = time.monotonic() + 5
    while not started.exists() and time.monotonic() < deadline:
        _advance(ctx, lease)
        time.sleep(0.01)
    assert started.exists()


def test_a_prompt_edit_leaves_the_running_check_to_finish(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    plan = (_check("one", "touch started; while [ ! -e go ]; do sleep 0.01; done"), _check("two", "printf later"))
    hub = _Hub(Plan("project", plan, 600))
    built: list[_Provider] = []

    def build(*args: object, **kwargs: object) -> _Provider:
        built.append(_Provider(tmp_path))
        return built[-1]

    monkeypatch.setattr(host_records_live, "build_workspace_provider", build)
    workspace, launch = HostWorkspace("ws1", root=str(tmp_path), prompt="before"), workspace_launch()
    host = HostWorkspaces(build_workspaces([workspace], tmp_path, launch=launch, revisions={"ws1": 1}))
    ctx, lease = _attempt(tmp_path, hub, _Provider(tmp_path))
    ctx = replace(ctx, workspaces=host)
    _start(ctx, lease, tmp_path / "started")

    edited = replace(workspace, prompt="after")
    current = host.current()
    host.set(build_workspaces([edited], tmp_path, launch=launch, locks=host.locks, revisions={"ws1": 2}, keep=current))
    assert host.prompt("ws1") == "after" and len(built) == 2
    _advance(ctx, lease)
    (tmp_path / "go").touch()

    report = _report(ctx, lease)
    assert report.outcome == "pass" and report.summary == "2/2 checks passed"
    assert [provider.deadlines for provider in built] == [[600, 600], []]
    assert ctx.stores.lease_record.attempt_count("ch", "node") == 1
    assert ctx.stores.lease_record.closure_reason(lease.lease_id) is None


@pytest.mark.parametrize("changed", ["route token", "binding"])
def test_a_changed_route_token_or_binding_fails_the_running_check(tmp_path: Path, changed: str) -> None:
    hub = _Hub(Plan("project", (_check("one", "touch started; sleep 20"),), 600))
    ctx, lease = _attempt(tmp_path, hub, _Provider(tmp_path))
    _start(ctx, lease, tmp_path / "started")
    worker = ctx.shell_runs.active[lease.lease_id]
    if changed == "route token":
        ctx.stores.tokens.set_route_token("ch", token="another", at=ctx.clock.now())
    else:
        environments, now = ctx.stores.environments, ctx.clock.now()
        environments.record_release(chunk_id="ch", environment_id="primary", released_at=now)
        environments.record_binding(
            chunk_id="ch",
            environment_id="primary",
            workdir=str(tmp_path / "moved"),
            bound_at=now,
            workspace_id="ws1",
            project_id="project",
        )
    _drive(ctx, lease)
    assert worker.cancel.is_set() and worker.done.is_set()
    assert ctx.stores.escalations.open_escalation_for_chunk("ch") is not None
    assert any("held binding changed" in fact.payload for fact in ctx.stores.outbound.pending_outbound())


def test_command_permit_requires_ownership_after_tick_prime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = _Hub(Plan("project", (_check("test", "touch unexpected"),), 10))
    ctx, lease = _attempt(tmp_path, hub, _Provider(tmp_path))
    ctx = replace(ctx, chunk_views=MemoizingChunkViewCache(hub))
    ctx.chunk_views.prime(["ch"])
    _advance(ctx, lease)
    worker = ctx.shell_runs.active[lease.lease_id]

    def unavailable(*args: object) -> None:
        raise HubClientError("offline")

    try:
        assert worker.ready.wait(5)
        with monkeypatch.context() as patch:
            patch.setattr(hub, "chunk_statuses", unavailable)
            _advance(ctx, lease)
            assert worker.ready.is_set() and not worker.cancel.is_set()
        ctx.chunk_views.prime(["ch"])
        hub.chunks["ch"] = replace(hub.chunks["ch"], status=ChunkStatus.PAUSED)
        _advance(ctx, lease)
        assert worker.cancel.is_set() and worker.done.wait(5)
        assert not (tmp_path / "unexpected").exists()
    finally:
        drain_shell(ctx, ManualMonotonicClock())


@pytest.mark.parametrize("stage", ["launch", "command", "submission"])
def test_stepper_drains_shell_before_disposal(tmp_path: Path, stage: str) -> None:
    command = "touch started; sleep 60" if stage == "command" else "touch started"
    hub = _Hub(Plan("project", (_check("test", command),), 600))
    ctx, lease = _attempt(tmp_path, hub, _Provider(tmp_path))
    config = RunnerConfig(runner_id=FIXTURE_RUNNER_ID, root=tmp_path, db_url="sqlite://")
    with loop_graph(config) as graph:
        stepper = stepper_of(graph)
        stepper._ctx = ctx  # pyright: ignore[reportPrivateUsage]
        _advance(ctx, lease)
        worker = ctx.shell_runs.active[lease.lease_id]
        try:
            assert worker.ready.wait(5)
            if stage != "launch":
                _advance(ctx, lease)
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    reached = worker.command_active() if stage == "command" else worker.report is not None
                    if reached:
                        break
                    time.sleep(0.01)
                else:
                    pytest.fail(f"worker did not reach {stage}")
            if stage == "submission":
                stepper.close()
            else:
                stepper.quiesce()
            assert worker.cancel.is_set() and worker.done.is_set() and not worker.unproven
            assert not ctx.shell_runs.active and not ctx.stores.outbound.pending_submission_lease_ids()
            if stage == "launch":
                assert not (tmp_path / "started").exists()
                assert _report(ctx, lease).outcome == "pass"
            else:
                assert worker.supervisor and worker.supervisor.receipt.exists()
        finally:
            worker.stop()
            stepper.close()


def test_shutdown_quarantines_a_worker_that_misses_cleanup_deadline(tmp_path: Path) -> None:
    entered, release = Event(), Event()

    class BlockedHub(_Hub):
        def check_plan(self, chunk_id: str, request: PlanRequest) -> Plan:
            entered.set()
            assert release.wait(10)
            return super().check_plan(chunk_id, request)

    hub = BlockedHub(Plan("project", (_check("test", "touch unexpected"),), 600))
    ctx, lease = _attempt(tmp_path, hub, _Provider(tmp_path))
    _advance(ctx, lease)
    worker = ctx.shell_runs.active[lease.lease_id]
    try:
        assert entered.wait(5)
        drain_shell(ctx, ManualMonotonicClock(), timeout=0)
        assert worker.cancel.is_set()
        assert ctx.stores.lease_record.closure_reason(lease.lease_id) == SHELL_QUARANTINED
        assert ctx.stores.environments.bindings_for_chunk("ch")
    finally:
        release.set()
    assert worker.done.wait(5) and not (tmp_path / "unexpected").exists()


def test_late_inspection_failure_escalates_before_any_launch(tmp_path: Path) -> None:
    _repo(tmp_path, "dirty", base=False)
    plan = (_check("first", "touch unexpected"), _check("test", "exit 0", "dirty", "changed"))
    hub, provider = _Hub(Plan("project", plan, 600)), _Provider(tmp_path)
    ctx, lease = _attempt(tmp_path, hub, provider)
    _drive(ctx, lease)
    assert ctx.stores.escalations.open_escalation_for_chunk("ch") is not None
    assert not provider.deadlines and not ctx.stores.outbound.pending_submission_lease_ids()
    assert any("dirty:test: inspect changes" in fact.payload for fact in ctx.stores.outbound.pending_outbound())


def test_retry_gets_a_new_plan_and_resnapshots_changes(tmp_path: Path) -> None:
    _repo(tmp_path, "clean")
    plan = (_check("first", "exit 1", "clean", "changed"), _check("missing", "exit 0", "dirty"))
    hub, provider = _Hub(Plan("project", plan, 600)), _Provider(tmp_path)
    envelope = make_envelope("ch", "Checks", node_id="node", choices=[("pass", "green"), ("fail", "red")])
    # A retry re-enters the exact pinned graph and node of the seeded lease.
    hub.envelopes["ch"] = replace(envelope, graph_id="graph", node=replace(envelope.node, mode="shell", retries_max=1))
    ctx, first = _attempt(tmp_path, hub, provider, retries=1)
    _drive(ctx, first)
    retry = ctx.stores.lease_record.active_lease_for_chunk("ch")
    assert retry and retry.epoch == 2 and retry.lease_id != first.lease_id
    assert not provider.deadlines
    (tmp_path / "clean" / "agent-edit").write_text("new")
    hub.check_plans["ch"] = Plan("project", (_check("first", "cat agent-edit", "clean", "changed"),), 20)
    hub.chunks["ch"] = replace(hub.chunks["ch"], latest_epoch=retry.epoch)
    OutboundDrain(ctx).run()
    _drive(ctx, retry)
    assert [r.epoch for _, r in hub.check_plan_calls] == [1, 2]
    assert provider.inspections == ["clean", "clean"]
    [fact] = ctx.stores.outbound.pending_outbound()
    assert buffered_completion(fact).choice == "pass" and provider.deadlines == [20]


def test_incompatible_holder_resumes_selection_and_delivery_on_the_same_lease(tmp_path: Path) -> None:
    hub, provider = _Hub(Plan("project", (), 600)), _Provider(tmp_path)
    ctx, lease = _attempt(tmp_path, hub, provider)
    attempts = ctx.stores.lease_record.attempt_count("ch", "node")
    plans: list[bytes] = []
    submissions: list[bytes] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        selection = request.url.path.endswith("/check-plan")
        requests = plans if selection else submissions
        requests.append(request.content)
        if len(requests) == 1:
            return httpx2.Response(409, json={"type": "urn:blizzard:problem:claim-incompatible"})
        if selection:
            return httpx2.Response(200, json={"project_id": "project", "candidates": [], "timeout_seconds": 600})
        return httpx2.Response(200, json={"outcome": "done"})

    with httpx2.Client(base_url="http://hub.test", transport=httpx2.MockTransport(respond)) as client:
        remote = HttpHubClient(client)
        hub.check_plan = remote.check_plan
        hub.submit_completion = remote.submit_completion
        _advance(ctx, lease)
        assert ctx.shell_runs.active[lease.lease_id].done.wait(5)
        _advance(ctx, lease)
        records = ctx.stores.lease_record
        assert records.shell_phase(lease.lease_id) == "admitted"
        assert not ctx.stores.outbound.pending_submission_lease_ids()
        _report(ctx, lease)
        assert len(plans) == 2 and plans[0] == plans[1]
        (original,) = ctx.stores.outbound.pending_outbound()
        OutboundDrain(ctx).run()
        AdvanceSweep(ctx).run()
        assert ctx.stores.outbound.pending_outbound() == [original]
        assert records.shell_phase(lease.lease_id) == "submitted"
        assert records.attempt_count("ch", "node") == attempts
        OutboundDrain(ctx).run()
        assert len(submissions) == 2 and submissions[0] == submissions[1]
        assert len(plans) == 2
        assert records.shell_phase(lease.lease_id) == "closed"
        assert not ctx.stores.outbound.pending_submission_lease_ids()


@pytest.mark.parametrize("displaced", [False, True])
def test_refused_plan_spends_a_retry_only_on_the_same_live_visit(tmp_path: Path, displaced: bool) -> None:
    class RefusingHub(_Hub):
        def check_plan(self, chunk_id: str, request: PlanRequest) -> Plan:
            if displaced:
                self.chunks[chunk_id] = replace(self.chunks[chunk_id], latest_epoch=request.epoch + 1)
            raise CheckPlanRefused("stale")

    hub, provider = RefusingHub(Plan("project", (), 600)), _Provider(tmp_path)
    ctx, lease = _attempt(tmp_path, hub, provider)
    _advance(ctx, lease)
    assert ctx.shell_runs.active[lease.lease_id].done.wait(5)
    _advance(ctx, lease)
    assert ctx.stores.lease_record.shell_phase(lease.lease_id) == "closed"
    assert not provider.deadlines and not ctx.stores.outbound.pending_submission_lease_ids()
    assert ctx.stores.lease_record.attempt_count("ch", "node") == (0 if displaced else 1)
    assert not ctx.shell_runs.active


def test_running_shell_renews_between_commands_through_local_pause(tmp_path: Path) -> None:
    hub = _Hub(Plan("project", (_check("first", "echo first >> ran"), _check("second", "echo second >> ran")), 60))
    ctx, lease = _attempt(tmp_path, hub, _Provider(tmp_path))
    clock = FixedClock(ctx.clock.now())
    ctx = replace(ctx, clock=clock)
    stores = ctx.stores
    activity = LocalLeaseService(
        clock,
        ctx.process,
        lease_record=stores.lease_record,
        liveness=stores.liveness,
        asks=stores.asks,
        environments=stores.environments,
        overload=stores.overload,
        elicitations=stores.elicitations,
        git_commits=stores.git_commit_declarations,
        takeovers=stores.takeover,
        escalations=stores.escalations,
        reads=transactions_over(stores.lease_record),
        stale_after=lambda: timedelta(seconds=5),
    )
    sweep = AdvanceSweep(ctx)
    sweep.run()
    worker = ctx.shell_runs.active[lease.lease_id]
    try:
        assert worker.ready.wait(5)
        sweep.run()
        assert worker.ready.wait(5)  # second launch barrier: the first command has returned
        ctx.pause.set_local_pause(paused=True, by="operator")
        for _ in range(2):
            clock.advance(timedelta(seconds=10))
            assert activity.list_active()[0].state == "stale"
            sweep.run()
            assert stores.liveness.latest_heartbeat(lease.lease_id) == clock.now()
            [current] = activity.list_active()
            assert current.state == "running" and current.last_heartbeat_at == clock.now()
            assert worker.ready.is_set() and (tmp_path / "ran").read_text() == "first\n"
        ctx.pause.set_local_pause(paused=False, by="operator")
        _drive(ctx, lease)
        assert stores.lease_record.shell_phase(lease.lease_id) == "submitted"
        assert (tmp_path / "ran").read_text() == "first\nsecond\n"
        assert len(hub.check_plan_calls) == 1
    finally:
        worker.stop()
        assert worker.done.wait(10)


def test_a_refused_scratch_directory_escalates_the_shell_attempt_unspent_naming_it(tmp_path: Path) -> None:
    from unittest.mock import patch

    from winter_fleet.runner.process.worker_scratch import ScratchOwnershipMismatchError

    foreign = tmp_path / "scratch" / "lease_abc123"
    hub, provider = _Hub(Plan("project", (_check("first", "touch unexpected"),), 600)), _Provider(tmp_path)
    ctx, lease = _attempt(tmp_path, hub, provider)
    with patch.object(WorkerScratchDirs, "ensure", side_effect=ScratchOwnershipMismatchError(foreign)):
        _drive(ctx, lease)
    assert ctx.stores.lease_record.closure_reason(lease.lease_id) == "scratch-refused"
    assert ctx.stores.escalations.open_escalation_for_chunk("ch") is not None
    assert any(str(foreign) in fact.payload for fact in ctx.stores.outbound.pending_outbound())
    assert not (tmp_path / "unexpected").exists()
