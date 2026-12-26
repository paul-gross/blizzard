"""ADVANCE for admitted shell attempts. A fresh ownership check gates every launch and submission."""

from __future__ import annotations

from typing import Protocol

from winter_fleet.foundation.artifacts import ArtifactKind
from winter_fleet.foundation.check_report import Report
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.clock import IMonotonicClock
from winter_fleet.foundation.leases import LeaseClosureReason
from winter_fleet.runner.environments.repository import IdentifiedBinding
from winter_fleet.runner.hub.check_plan import PlanRequest
from winter_fleet.runner.hub.client import ChunkNotFoundError, HubClientError
from winter_fleet.runner.hub.outbound import CompletionFacts
from winter_fleet.runner.hub.outbound_buffer import COMPLETION_KIND
from winter_fleet.runner.leases.model import Lease, ShellAttempt
from winter_fleet.runner.lifecycle import shell_crash
from winter_fleet.runner.lifecycle.attempt import Attempt, AttemptContext
from winter_fleet.runner.lifecycle.registration import registered_runner_id
from winter_fleet.runner.lifecycle.shell_runs import cancel_shell
from winter_fleet.runner.lifecycle.shell_worker import ShellWorker
from winter_fleet.runner.lifecycle.spawn import Spawner, SpawnStores
from winter_fleet.runner.node_steps.chunk_state import ChunkState
from winter_fleet.runner.node_steps.submissions import Completion, CompletionArtifact
from winter_fleet.runner.transactions import IRunnerUnits

__all__ = ["advance_shell", "cancel_shell", "drain_shell"]


class ShellStores(SpawnStores, Protocol):
    @property
    def transactions(self) -> IRunnerUnits: ...


class ShellContext(AttemptContext, Protocol):
    @property
    def stores(self) -> ShellStores: ...


def drain_shell(ctx: ShellContext, clock: IMonotonicClock, *, timeout: float = 12) -> None:
    """With tick admission closed, revoke every launch before waiting on a shared cleanup deadline."""
    active = ctx.shell_runs.active
    if not active:
        return
    deadline = clock.monotonic() + timeout
    for worker in active.values():
        worker.stop()
    phases = ctx.stores.lease_record.shell_phases(active.keys())
    for lease_id, worker in tuple(active.items()):
        if not worker.done.wait(max(0, deadline - clock.monotonic())) or worker.unproven:
            if lease := ctx.stores.lease_record.active_lease(lease_id):
                Attempt(ctx, lease).quarantine_shell()
        elif worker.supervisor is not None and phases.get(lease_id) == "admitted":
            # Before launch the same lease can start again. Only a running journal needs its receipt.
            ctx.worker_scratch.remove(lease_id)
        del active[lease_id]


def _primary(view: ChunkState, held: tuple[IdentifiedBinding, ...]) -> IdentifiedBinding | None:
    ids = view.route_environment_ids
    if not ids or not view.route_workspace_id or len(ids) != len(held):
        return None
    by_id = {row.binding.environment_id: row for row in held}
    if len(by_id) != len(ids) or set(ids) != by_id.keys():
        return None
    primary = by_id[ids[0]]
    project = primary.binding.project_id
    if not project or view.project_id not in (None, project):
        return None
    for row in held:
        binding = row.binding
        if binding.workspace_id != view.route_workspace_id or binding.project_id != project:
            return None
    return primary


def _fail(ctx: ShellContext, lease: Lease, journal: ShellAttempt, detail: str) -> None:
    if cancel_shell(ctx, lease):
        Attempt(ctx, lease, journal=journal).fail(reason=LeaseClosureReason.FAILED, via=f"shell {detail}")


def advance_shell(ctx: ShellContext, lease: Lease, journal: ShellAttempt) -> None:
    """Start one plan read or advance the existing worker without waiting for it."""
    phase = journal.phase
    worker = ctx.shell_runs.active.get(lease.lease_id)
    if phase not in ("admitted", "running"):
        cancel_shell(ctx, lease)
        return
    if phase == "running" and worker is None:
        return  # recovery owns a running journal without its original control writer
    if worker is not None and worker.done.is_set() and worker.unproven:
        del ctx.shell_runs.active[lease.lease_id]
        Attempt(ctx, lease, journal=journal).quarantine_shell()
        return
    if worker is not None and worker.done.is_set() and worker.refused:
        # A refusal alone does not prove displacement. Keep the worker marker
        # through outages so a retry cannot read another plan on this lease.
        ctx.chunk_views.invalidate(lease.chunk_id)
        Attempt(ctx, lease, journal=journal).reject_shell(via="shell plan refused")
        if ctx.stores.lease_record.closure_reason(lease.lease_id) is not None:
            ctx.shell_runs.active.pop(lease.lease_id, None)
        return
    # FILL can take a long time after the tick's bulk read. Only grant a
    # permit for a barrier already raised when we refresh ownership.
    ready = worker is not None and worker.ready.is_set()
    if ready:
        ctx.chunk_views.invalidate(lease.chunk_id)
    try:
        view = ctx.chunk_views.get(lease.chunk_id)
    except ChunkNotFoundError:
        cancel_shell(ctx, lease)
        return
    except HubClientError:
        return
    runner_id = registered_runner_id(ctx.identity)
    if (
        not runner_id
        or not view.route_id
        or (worker is not None and view.route_id != worker.route_id)
        or view.route_runner_id != runner_id
        or (view.latest_epoch is not None and view.latest_epoch > lease.epoch)
        or view.status != ChunkStatus.RUNNING
        or view.pause is not None
        or any(epoch >= lease.epoch for epoch in view.restart_epochs)
    ):
        cancel_shell(ctx, lease)
        return
    token = ctx.stores.tokens.route_token(lease.chunk_id)
    held = ctx.stores.environments.identified_held_bindings(lease.chunk_id)
    primary = _primary(view, held)
    if primary is None or not token:
        _fail(ctx, lease, journal, "workspace: missing or mismatched route binding")
        return
    provider = ctx.workspaces.provider(primary.binding.workspace_id)
    if provider is None:
        _fail(ctx, lease, journal, f"{primary.binding.environment_id}: workspace provider unavailable")
        return
    if worker is None:
        request = PlanRequest(token, lease.lease_id, lease.epoch, lease.node_id)
        worker = ShellWorker(
            primary,
            provider,
            request,
            ctx.worker_scratch,
            view.route_id,
            ctx.shell_runs.supervision,
            ctx.flags.marks_sessions,
        )
        ctx.shell_runs.active[lease.lease_id] = worker
        worker.start(ctx.hub)
        return
    # A workspace edit replaces the provider; the check finishes on the one it launched with.
    if worker.primary != primary or worker.request.route_token != token:
        _fail(ctx, lease, journal, f"{primary.binding.environment_id}: held binding changed")
        return
    done = worker.done.is_set()
    if worker.report is not None and not worker.cancel.is_set():
        _submit(ctx, lease, token, worker.report)
        worker.release.set()
        del ctx.shell_runs.active[lease.lease_id]
    elif done:
        if worker.deferred:
            # No plan or command was issued. Retry selection on the admitted lease.
            del ctx.shell_runs.active[lease.lease_id]
        elif worker.scratch_refused is not None:
            del ctx.shell_runs.active[lease.lease_id]
            if cancel_shell(ctx, lease):
                Attempt(ctx, lease, journal=journal).escalate_scratch_mismatch(worker.scratch_refused, via="shell")
        elif not worker.refused:
            _fail(ctx, lease, journal, f"{worker.stage}: {worker.failure or 'interrupted'}")
    elif worker.command_active():
        shell_crash.ACTIVE_COMMAND.reached()
    elif ready and not worker.cancel.is_set():
        if not Spawner(ctx).brakes().starts_processes:
            return
        supervisor = worker.supervisor
        if phase == "admitted" and supervisor is not None:
            shell_crash.BEFORE_RUNNING.reached()
            ctx.stores.lease_record.record_shell_running(
                lease.lease_id,
                supervisor_pid=supervisor.pid,
                incarnation=worker.incarnation,
                boot_id=supervisor.boot_id,
                start_ticks=supervisor.start_ticks,
                at=ctx.clock.now(),
            )
            shell_crash.RUNNING.reached()
            if ctx.events is not None:
                ctx.events.publish_lease_changed(lease.lease_id, lease.chunk_id, cause="spawned")
        worker.permit()


def _submit(ctx: ShellContext, lease: Lease, token: str, report: Report) -> None:
    shell_crash.CAPTURED.reached()
    completion = Completion(
        choice=report.outcome,
        epoch=lease.epoch,
        from_node_id=lease.node_id,
        route_token=token,
        lease_id=lease.lease_id,
        artifacts=[CompletionArtifact(name="check-report", kind=ArtifactKind.ASSET, content=report.model_dump_json())],
    )
    facts = CompletionFacts(ctx)
    with ctx.stores.transactions.begin() as unit:
        transaction = unit.lock_set(leases=[lease.lease_id])
        seq = facts.completion(lease, completion, at=ctx.clock.now(), transaction=transaction)
    shell_crash.BUFFERED.reached()
    facts.published(seq, COMPLETION_KIND, lease.chunk_id, lease.lease_id)
