"""The winter workspace-provider binding (``bzh:pluggable-seams``).

Drives the **real** winter CLI against a workspace root, in the commands of the CLI generation it is given. The pool is
static config and held-ness is passed in, so it keeps no allocation state. ``acquire`` resets to base and moves each
targeted worktree onto its target's branch, raising :class:`EnvironmentPreparationError` rather than leaving a
half-reset env; ``release`` defers cleaning to the next acquire."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator, Sequence
from functools import partial
from pathlib import Path
from typing import Protocol

from winter_fleet.foundation.logging import get_logger
from winter_fleet.runner.environments.checks import CheckOperations, ICheckInspection
from winter_fleet.runner.environments.internal import check_manifest
from winter_fleet.runner.environments.internal.winter_commands import WINTER, WinterCommands
from winter_fleet.runner.environments.provider import (
    AcquiredEnvironment,
    EnvironmentPreparationError,
    IWorkspaceProvider,
    RepoBinding,
    TargetBranchMissingError,
    WorkspaceAcquisitionError,
    WorktreeTarget,
    refuse_unmatched_overrides,
    target_naming,
)

_log = get_logger("winter_fleet.runner.env")

# The step name attached to pass-scoped (not per-env) preparation failures.
_WORKSPACE_SCOPE = "workspace"


class _WinterCli(Protocol):
    """The winter-CLI sub-seam the provider drives."""

    def run(self, workspace_root: Path, args: Sequence[str]) -> None: ...
    def capture(self, workspace_root: Path, args: Sequence[str]) -> str: ...


class _EnvGit(Protocol):
    """The untracked-file-clean and origin-read sub-seam the provider drives."""

    def clean_environment(self, env_workdir: Path) -> None: ...
    def origin_url(self, repo_workdir: Path) -> str: ...
    def has_remote_branch(self, repo_workdir: Path, branch: str) -> bool: ...


class WinterWorkspaceProvider(CheckOperations):
    """The winter binding — full winter-driven reset-on-acquire over a real workspace."""

    def __init__(
        self,
        workspace_root: str,
        *,
        env_pool: Sequence[str],
        base_branch: str = "main",
        spawn_root: str = "",
        winter: _WinterCli,
        commands: WinterCommands = WINTER,
        git: _EnvGit,
        held_ids: Callable[[], list[str]] | None = None,
        inspection: ICheckInspection | None = None,
    ) -> None:
        super().__init__(inspection)
        self._held_ids = held_ids
        self._local_holds: set[str] = set()
        self._workspace_root = Path(workspace_root)
        self._pool = tuple(env_pool)
        # The configured workspace-wide spawn cwd, verbatim — ``""`` when unset, which
        # differs from ``workspace_root``, the directory winter itself is driven from.
        self._spawn_root = spawn_root
        self._base_branch = base_branch
        self._winter = winter
        self._commands = commands
        self._git = git
        self._service_bound: bool | None = None
        # Manifest reads cannot overlap a reset: the served API and the loop use
        # this same provider from different threads.
        self._lock = threading.RLock()
        # Per-env repo manifests, memoized: a miss costs a `winter` invocation plus a git
        # call per repo. `_prepare` is the one place an entry is dropped.
        self._repos: dict[str, list[RepoBinding]] = {}

    def spawn_root(self) -> str:
        return self._spawn_root

    def require_held(self, environment_id: str) -> dict[Path, tuple[int, int]]:
        held = self._held_ids() if self._held_ids is not None else self._local_holds
        if environment_id not in held:
            raise RuntimeError(f"{environment_id}: environment not held")
        return check_manifest.validate(self._workspace_root / environment_id, self.inspection)

    def capacity(self) -> int:
        return len(self._pool)

    def claim_limit(self) -> int:
        return len(self._pool)

    def pool(self) -> tuple[str, ...]:
        return self._pool

    def environment_workdirs(self) -> dict[str, str]:
        return {env: str(self._workspace_root / env) for env in self._pool}

    def honors_targets(self) -> bool:
        return True

    def acquire(
        self, chunk_id: str, count: int, held_ids: list[str], targets: Sequence[WorktreeTarget] = ()
    ) -> list[AcquiredEnvironment]:
        with self._lock:
            acquired = self._acquire(chunk_id, count, held_ids, targets)
            if self._held_ids is None:
                self._local_holds.update(item.environment_id for item in acquired)
            return acquired

    def _acquire(
        self, chunk_id: str, count: int, held_ids: list[str], targets: Sequence[WorktreeTarget]
    ) -> list[AcquiredEnvironment]:
        free = [env for env in self._pool if env not in set(held_ids)]
        if len(free) < count:
            raise WorkspaceAcquisitionError(
                f"pool exhausted: need {count}, {len(free)} free (pool={list(self._pool)}, held={held_ids})"
            )
        # Standalone repos are workspace-global, so refresh them once per reset
        # pass rather than repeating the pull for every env in the pass.
        self._step(
            _WORKSPACE_SCOPE,
            "refresh-standalones",
            lambda: self._winter.run(self._workspace_root, self._commands.refresh_standalones),
        )
        acquired: list[AcquiredEnvironment] = []
        for env in free[:count]:
            workdir = self._prepare(env, targets)
            acquired.append(AcquiredEnvironment(environment_id=env, workdir=str(workdir)))
        _log.info("acquired environments", chunk_id=chunk_id, envs=[a.environment_id for a in acquired])
        return acquired

    def release(self, environment_id: str) -> None:
        # The store owns production holds. Standalone providers have only their own acquisitions.
        self._local_holds.discard(environment_id)
        _log.info("released environment (no-op mark)", environment_id=environment_id)

    def repos(self, environment_id: str) -> list[RepoBinding]:
        """Winter's worktree listing, narrowed to ``environment_id``'s worktrees.

        The layout is *read*, never derived. Narrowing to ``kind == "worktree"`` drops the
        standalone clones: only the env's own worktree is the worker's to touch, and each
        ``origin_url`` is read from it rather than from the caller's enclosing repo."""
        with self._lock:
            return self._repos_for(environment_id)

    def _repos_for(self, environment_id: str) -> list[RepoBinding]:
        cached = self._repos.get(environment_id)
        if cached is not None:
            return list(cached)
        env_workdir = self._workspace_root / environment_id
        bindings: list[RepoBinding] = []
        for name, path in self._worktrees(environment_id):
            bindings.append(
                RepoBinding(
                    environment_id=environment_id,
                    name=name,
                    relpath=str(path.relative_to(env_workdir)),
                    origin_url=self._git.origin_url(path),
                )
            )
        self._repos[environment_id] = bindings
        return list(bindings)

    def _worktrees(self, environment_id: str) -> Iterator[tuple[str, Path]]:
        raw = self._winter.capture(self._workspace_root, self._commands.worktrees)
        for entry in json.loads(raw):
            if entry.get("kind") == "worktree" and entry.get("env") == environment_id:
                yield str(entry["repo"]), Path(entry["path"])

    def _prepare(self, env: str, targets: Sequence[WorktreeTarget]) -> Path:
        """Reset-on-acquire: return the env fully reset to base, its targeted worktrees on their targets, and
        working."""
        # Clear before and after, including on failure: an in-flight reset may
        # change membership even when a later preparation step raises.
        self.reset_checks(env)
        self._repos.pop(env, None)
        try:
            workdir = self._reset(env, targets)
            if self._inspection is not None:
                self._step(env, "check-manifest", lambda: self._capture_checks(env, workdir))
            return workdir
        finally:
            self._repos.pop(env, None)

    def _capture_checks(self, env: str, workdir: Path) -> None:
        if not workdir.exists():
            check_manifest.manifest_path(workdir).unlink(missing_ok=True)
            return
        paths = (str(path.relative_to(workdir)) for _, path in self._worktrees(env))
        check_manifest.capture(workdir, paths, self.inspection)

    def _reset(self, env: str, targets: Sequence[WorktreeTarget]) -> Path:
        workdir = self._workspace_root / env
        run = self._winter.run
        root = self._workspace_root
        commands = self._commands
        fresh = not workdir.is_dir()
        if fresh:
            # First acquire of a pool env: init materializes it fresh off the base —
            # already clean and disconnected, so the reset steps have nothing to undo.
            self._step(env, "init", lambda: run(root, [*commands.create, env]))
        else:
            self._step(env, "fetch", lambda: run(root, [*commands.fetch, env]))
            # Forced base checkout, then disconnect — the all-or-nothing reset that
            # discards whatever branch/commit/tracking state the last tenant left.
            self._step(env, "checkout-base", lambda: run(root, [*commands.checkout, env, self._base_branch, "--force"]))
            self._step(env, "disconnect", lambda: run(root, [*commands.disconnect, env]))
            # Membership reconcile runs *after* the disconnect, so init's upstream
            # inference has no connected sibling to re-infer a stale branch from.
            self._step(env, "init", lambda: run(root, [*commands.create, env]))
        self._move_to_targets(env, targets, fetched=not fresh)
        # Winter's forced checkout hard-resets tracked state but leaves untracked
        # files; the clean is the one remaining raw-git step.
        self._step(env, "clean", lambda: self._git.clean_environment(workdir))
        if self._service_orchestrator_bound():
            # The previous tenant's services must die before reprovision brings the
            # env back to a working state against the fresh tree.
            self._step(env, "service-down", lambda: run(root, [*commands.service_down, env]))
        self._step(env, "provision", lambda: run(root, [*commands.provision, env]))
        return workdir

    def _move_to_targets(self, env: str, targets: Sequence[WorktreeTarget], *, fetched: bool) -> None:
        """Move each worktree of ``env`` a target names onto ``origin/<branch>``, one worktree at a time, and touch no
        other — the env-wide base checkout already put every worktree on the workspace's branch, so a previous
        tenant's targets never carry over. ``fetched`` when this reset already fetched the env; a fresh one fetches
        first. A target branch absent on its origin, or an override target matching no worktree, aborts the acquire,
        never falling back to the workspace's."""
        if not targets:
            return
        workdir = self._workspace_root / env
        matched: list[tuple[RepoBinding, WorktreeTarget]] = []
        for binding in self._repos_for(env):
            target = target_naming(targets, binding.origin_url, binding.name)
            if target is not None:
                matched.append((binding, target))
        refuse_unmatched_overrides(env, targets, [target for _, target in matched])
        if not matched:
            return
        run = self._winter.run
        root = self._workspace_root
        if not fetched:
            self._step(env, "fetch", lambda: run(root, [*self._commands.fetch, env]))
        for binding, target in matched:
            if not self._git.has_remote_branch(workdir / binding.relpath, target.base_branch):
                _log.error(
                    "target branch absent on origin",
                    environment_id=env,
                    repository=target.qualified,
                    branch=target.base_branch,
                )
                raise TargetBranchMissingError(
                    environment_id=env, repository=target.qualified, branch=target.base_branch
                )
            worktree, ref = f"{env}/{binding.name}", f"origin/{target.base_branch}"
            args = [*self._commands.reset, worktree, ref, "--hard", "--force"]
            self._step(env, "target", partial(run, root, args))

    def _service_orchestrator_bound(self) -> bool:
        """Whether the workspace binds a service orchestrator, read once per provider.

        Winter's service teardown exits non-zero in a workspace with no orchestrator, so the
        slot is probed once as a config fact rather than caught at teardown time.
        """
        if self._service_bound is None:

            def probe() -> None:
                raw = self._winter.capture(self._workspace_root, self._commands.service_probe)
                self._service_bound = self._commands.binds_services(raw)

            self._step(_WORKSPACE_SCOPE, "service-probe", probe)
        return bool(self._service_bound)

    def _step(self, env: str, step: str, action: Callable[[], None]) -> None:
        """Run one reset step; a failure aborts the acquire, attributed to (step, env)."""
        try:
            action()
        except Exception as exc:
            _log.error("reset-on-acquire step failed", environment_id=env, step=step, detail=str(exc))
            raise EnvironmentPreparationError(
                f"reset-on-acquire step {step!r} failed for env {env!r}: {exc}",
                environment_id=env,
                step=step,
            ) from exc


_workspace_provider_conforms: type[IWorkspaceProvider] = WinterWorkspaceProvider
