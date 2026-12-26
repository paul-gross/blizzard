"""Off-loop plan selection and capture. Only ADVANCE can release a command for launch."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event, Thread
from uuid import uuid4

from winter_fleet.foundation.check_report import Report, Result, Tail
from winter_fleet.foundation.roles import domain_model
from winter_fleet.runner.environments.checks import CheckTarget
from winter_fleet.runner.environments.provider import IWorkspaceChecks
from winter_fleet.runner.environments.repository import IdentifiedBinding
from winter_fleet.runner.hub.check_plan import Candidate, Plan, PlanRequest
from winter_fleet.runner.hub.client import CheckPlanDeferred, CheckPlanRefused, ICheckPlanner
from winter_fleet.runner.process.check_supervisor import CheckSupervisor, CleanupUnproven, ICheckSupervision
from winter_fleet.runner.process.child_env import StepToolProfile
from winter_fleet.runner.process.worker_scratch import IWorkerScratchDirs, ScratchOwnershipMismatchError


def _target(candidate: Candidate) -> CheckTarget | None:
    repo = candidate.target
    if repo is None:
        return None
    return CheckTarget(worktree=repo, origins=candidate.origins)


def _label(candidate: Candidate) -> str:
    name = candidate.target.repository_slug if candidate.target else "workspace"
    return f"{name}:{candidate.slug}"


@domain_model
@dataclass(frozen=True)
class _Selected:
    candidate: Candidate
    target: CheckTarget | None


@dataclass
class ShellWorker:
    """A single producer of bounded results. Store access stays on the loop thread."""

    primary: IdentifiedBinding
    provider: IWorkspaceChecks
    request: PlanRequest = field(repr=False)
    scratch: IWorkerScratchDirs
    route_id: str
    supervision: ICheckSupervision
    #: Whether a command launched now is marked as a fleet session's.
    marked: Callable[[], bool]
    incarnation: str = field(default_factory=lambda: uuid4().hex, init=False)
    cancel: Event = field(default_factory=Event)
    ready: Event = field(default_factory=Event)
    release: Event = field(default_factory=Event)
    executing: Event = field(default_factory=Event)
    done: Event = field(default_factory=Event)
    report: Report | None = field(default=None, repr=False)
    stage: str = "workspace: plan"
    failure: str | None = None
    refused: bool = False
    deferred: bool = False
    supervisor: CheckSupervisor | None = None
    unproven: bool = False
    #: Set when the lease's scratch path holds a directory it does not own; the attempt escalates, never retries.
    scratch_refused: ScratchOwnershipMismatchError | None = None

    def start(self, hub: ICheckPlanner) -> None:
        try:
            Thread(target=self._drive, args=(hub,), name=f"checks-{self.request.lease_id}", daemon=True).start()
        except RuntimeError:
            self.failure = "could not start check worker"
            self.done.set()

    def stop(self) -> None:
        self.cancel.set()
        if self.supervisor is not None:
            self.supervisor.cancel()
        self.release.set()

    def permit(self) -> None:
        if self.ready.is_set():
            self.ready.clear()
            self.release.set()

    def command_active(self) -> bool:
        """Exclude the provider's last worktree validation before it sends the spawn request."""
        if not self.executing.is_set() or self.supervisor is None:
            return False
        return self.supervisor.command_active()

    def _drive(self, hub: ICheckPlanner) -> None:
        try:
            if self.cancel.is_set():
                return
            binding = self.primary.binding
            plan = hub.check_plan(binding.chunk_id, self.request)
            if self.cancel.is_set():
                return
            self.stage = "workspace: project binding"
            if plan.project_id != binding.project_id:
                self.failure = "project mismatch"
                return
            try:
                selected = self._select(plan)
            except CleanupUnproven:
                raise
            except RuntimeError as exc:
                # Worktree inspection errors identify the refused Git operation, never its output.
                self.failure = str(exc)
                return
            if self.cancel.is_set():
                return
            if not selected:
                self.report = Report.from_results([])
                return
            self.stage = "workspace: supervisor setup"
            scratch = self.scratch.ensure(self.request.lease_id)
            if not scratch:
                self.failure = "lease scratch unavailable"
                return
            profile = self.provider.check_profile()
            if profile is None:
                self.failure = "workspace checks unavailable"
                return
            receipt = Path(scratch) / f"shell-clean-{self.incarnation}"
            with CheckSupervisor(
                self.supervision.channel(receipt, StepToolProfile(profile, self.marked))
            ) as supervisor:
                self.supervisor = supervisor
                self._run(supervisor, selected, plan.timeout_seconds)
        except CheckPlanDeferred:
            self.deferred = True
        except CheckPlanRefused:
            self.refused = True
        except CleanupUnproven:
            self.unproven = True
        except ScratchOwnershipMismatchError as exc:
            self.scratch_refused = exc
        except Exception as exc:
            # Provider, transport and validation exceptions can contain commands, tokens or raw streams.
            self.failure = type(exc).__name__
        finally:
            self.done.set()

    def _run(self, supervisor: CheckSupervisor, selected: list[_Selected], timeout: int) -> None:
        results: list[Result] = []
        for check in selected:
            if self.cancel.is_set():
                return
            self.ready.set()
            self.release.wait()
            self.release.clear()
            if self.cancel.is_set():
                return
            if not results:
                supervisor.start()
            results.append(self._execute(check, timeout, supervisor))
        if not self.cancel.is_set():
            supervisor.finish()
            self.report = Report.from_results(results)
            self.release.wait()  # keep the supervisor until submission commits

    def _select(self, plan: Plan) -> list[_Selected]:
        self.stage = "workspace: preflight"
        binding = self.primary.binding
        self.provider.check_root(binding.environment_id, None, acquired=binding.workdir)
        selected: list[_Selected] = []
        changes: dict[str, bool] = {}
        for candidate in plan.candidates:
            if self.cancel.is_set():
                break
            self.stage = f"{_label(candidate)}: preflight"
            target = _target(candidate)
            if target is not None:
                self.provider.check_root(binding.environment_id, target)
            if target is not None and candidate.policy == "changed":
                self.stage = f"{_label(candidate)}: inspect changes"
                key = target.worktree.repository_id
                if key not in changes:
                    changes[key] = self.provider.changed(binding.environment_id, target)
                if not changes[key]:
                    continue
            selected.append(_Selected(candidate, target))
        return selected

    def _execute(self, check: _Selected, timeout: int, supervisor: CheckSupervisor) -> Result:
        candidate = check.candidate
        if self.cancel.is_set():
            raise RuntimeError("cancelled")
        self.stage = f"{_label(candidate)}: run/capture"
        self.executing.set()
        try:
            captured = self.provider.run_check(
                self.primary.binding.environment_id,
                check.target,
                candidate.command,
                candidate.timeout_seconds or timeout,
                self.cancel,
                supervisor,
            )
        finally:
            self.executing.clear()
        return Result(
            repository_id=candidate.target.repository_id if candidate.target else None,
            repository_slug=candidate.target.repository_slug if candidate.target else None,
            repository_name=candidate.repository_name,
            slug=candidate.slug,
            exit_code=captured.exit_code,
            timed_out=captured.timed_out,
            passed=captured.exit_code == 0 and not captured.timed_out,
            stdout=Tail(text=captured.stdout.text, truncated=captured.stdout.truncated),
            stderr=Tail(text=captured.stderr.text, truncated=captured.stderr.truncated),
        )
