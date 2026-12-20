"""Folder-backed workspace binding: shared git clones and per-chunk worktrees."""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Callable, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Protocol

from winter_fleet.foundation.untyped import as_list, as_table
from winter_fleet.runner.environments.checks import CheckOperations, ICheckInspection
from winter_fleet.runner.environments.internal import check_manifest
from winter_fleet.runner.environments.internal.git import EnvGitError
from winter_fleet.runner.environments.provider import (
    AcquiredEnvironment,
    EnvironmentPreparationError,
    IWorkspaceProvider,
    RepoBinding,
    TargetBranchMissingError,
    TargetUnmatchedError,
    WorkspaceAcquisitionError,
    WorkspaceRepo,
    WorktreeTarget,
    refuse_unmatched_overrides,
    target_naming,
)

_MANAGED = ".blizzard-basic-env"
_ACTIVE = ".blizzard-active"
_REPOS_DIR = ".blizzard-manifests"
# An initial clone can outlast the reset bound without failing preparation.
CLONE_TIMEOUT = 300


class _CaptureGit(Protocol):
    """The git sub-seam the provider drives."""

    def capture(self, cwd: Path, *args: str) -> str: ...


class BasicWorkspaceProvider(CheckOperations):
    """Allocate clean worktrees, retaining released folders until capacity pressure.

    Injected held ids are the capacity and manifest authority; without them an active marker is."""

    def __init__(
        self,
        workspace_root: str,
        *,
        repos: Sequence[WorkspaceRepo],
        max_environments: int = 10,
        base_branch: str = "main",
        held_ids: Callable[[], list[str]] | None = None,
        git: _CaptureGit,
        inspection: ICheckInspection | None = None,
    ) -> None:
        super().__init__(inspection)
        self._root = Path(workspace_root).resolve()
        self._repos = tuple(repos)
        self._cap = max_environments
        self._branch = base_branch
        self._held_ids = held_ids
        self._run_git = git

    @property
    def root(self) -> Path:
        return self._root

    def _git(self, cwd: Path, *args: str) -> str:
        return self._run_git.capture(cwd, *args).strip()

    def _environments(self) -> list[Path]:
        if not self._root.exists():
            return []
        return [p for p in self._root.iterdir() if p.is_dir() and (p / _MANAGED).exists()]

    def _manifest_path(self, env: Path) -> Path:
        return self._root / _REPOS_DIR / f"{env.name}.json"

    def _remove(self, env: Path) -> None:
        projects = self._root / "projects"
        if projects.is_dir():
            # Include clones removed from the current config: their worktrees still
            # belong to this environment until its next acquisition or eviction.
            for clone in projects.iterdir():
                worktree = env / clone.name
                if not clone.is_dir() or not (clone / ".git").is_dir():
                    continue
                if worktree.exists() or worktree.is_symlink():
                    registered = any(
                        line == f"worktree {worktree}"
                        for line in self._git(clone, "worktree", "list", "--porcelain").splitlines()
                    )
                    if registered:
                        self._git(clone, "worktree", "remove", "--force", str(worktree))
                    elif worktree.is_dir() and not worktree.is_symlink():
                        shutil.rmtree(worktree)
                    else:
                        worktree.unlink()
                self._git(clone, "worktree", "prune")
        if env.exists():
            shutil.rmtree(env)
        self._manifest_path(env).unlink(missing_ok=True)
        check_manifest.manifest_path(env).unlink(missing_ok=True)

    def honors_targets(self) -> bool:
        return True

    def acquire(
        self, chunk_id: str, count: int, held_ids: list[str], targets: Sequence[WorktreeTarget] = ()
    ) -> list[AcquiredEnvironment]:
        if not self._repos:
            raise WorkspaceAcquisitionError("basic workspace requires at least one [[workspace_repo]]")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", chunk_id) or chunk_id == "projects":
            raise WorkspaceAcquisitionError(f"unsafe chunk identifier {chunk_id!r}")
        if count < 0:
            raise WorkspaceAcquisitionError(f"invalid environment count {count}")
        held = set(held_ids)
        if len(held) + count > self._cap:
            raise WorkspaceAcquisitionError(
                f"environment cap {self._cap} exceeded: {len(held)} held, {count} requested"
            )
        self._root.mkdir(parents=True, exist_ok=True)
        existing = self._environments()
        # A prior release can be interrupted on either side of its store write.
        for env in existing:
            marker = env / _ACTIVE
            if env.name in held:
                marker.touch()
            else:
                marker.unlink(missing_ok=True)
        selected: list[Path] = []
        index = 0
        while len(selected) < count:
            index += 1
            name = chunk_id if index == 1 else f"{chunk_id}--{index}"
            candidate = self._root / name
            if candidate.name in held:
                continue
            if candidate.exists() and candidate not in existing:
                raise WorkspaceAcquisitionError(f"environment path already exists: {candidate}")
            if candidate in existing and (candidate / _MANAGED).read_text() != chunk_id:
                continue
            selected.append(candidate)
        # Refuse before touching any held environment. Reclaim the oldest released
        # worktrees only when a new allocation needs room.
        surplus = len(existing) + sum(p not in existing for p in selected) - self._cap
        evictable = sorted(
            (p for p in existing if p.name not in held and p not in selected), key=lambda p: p.stat().st_mtime
        )
        if surplus > len(evictable):
            raise WorkspaceAcquisitionError(f"environment cap {self._cap} reached")
        acquired: list[AcquiredEnvironment] = []
        try:
            for env in evictable[:surplus]:
                self._remove(env)
            for env in selected:
                self._prepare(env, chunk_id, targets)
                acquired.append(AcquiredEnvironment(env.name, str(env)))
            for env in selected:
                (env / _ACTIVE).touch()
            return acquired
        except (OSError, EnvGitError, WorkspaceAcquisitionError) as exc:
            for env in selected:
                if (env / _MANAGED).exists():
                    # Preserve the preparation failure even if cleanup cannot finish.
                    with suppress(OSError, EnvGitError):
                        self._remove(env)
            if isinstance(exc, (TargetBranchMissingError, TargetUnmatchedError)):
                raise
            failing = selected[len(acquired)] if len(acquired) < len(selected) else self._root
            raise EnvironmentPreparationError(
                f"basic workspace preparation failed for {failing.name}: {exc}",
                environment_id=failing.name,
                step="git-worktree",
            ) from exc

    def _prepare(self, env: Path, chunk_id: str, targets: Sequence[WorktreeTarget]) -> None:
        self.reset_checks(env.name)
        if (env / _MANAGED).exists():
            self._remove(env)
        env.mkdir(exist_ok=True)
        (env / _MANAGED).write_text(chunk_id)
        (env / _ACTIVE).unlink(missing_ok=True)
        refuse_unmatched_overrides(
            env.name, targets, [t for repo in self._repos if (t := target_naming(targets, repo.url, repo.name))]
        )
        projects = self._root / "projects"
        projects.mkdir(exist_ok=True)
        for repo in self._repos:
            clone = projects / repo.name
            if not clone.exists():
                self._git(projects, "clone", "--", repo.url, repo.name)
            elif self._git(clone, "remote", "get-url", "origin") != repo.url:
                raise WorkspaceAcquisitionError(f"clone origin changed for {repo.name!r}")
            # A repository a target names starts on the target's branch; every other on the workspace's.
            target = target_naming(targets, repo.url, repo.name)
            branch = target.base_branch if target is not None else self._branch
            if target is not None and not self._remote_has(clone, branch):
                raise TargetBranchMissingError(environment_id=env.name, repository=target.qualified, branch=branch)
            self._git(clone, "fetch", "origin", branch)
            self._git(clone, "worktree", "prune")
            self._git(clone, "worktree", "add", "--detach", str(env / repo.name), f"origin/{branch}")
        self._manifest_path(env).parent.mkdir(exist_ok=True)
        self._manifest_path(env).write_text(json.dumps([{"name": repo.name, "url": repo.url} for repo in self._repos]))
        if self._inspection is not None:
            try:
                check_manifest.capture(env, (repo.name for repo in self._repos), self.inspection)
            except RuntimeError as exc:
                raise WorkspaceAcquisitionError(str(exc)) from exc

    def _remote_has(self, clone: Path, branch: str) -> bool:
        """Whether ``clone``'s origin holds ``branch`` now."""
        ref = f"refs/heads/{branch}"
        # `ls-remote` tail-matches its pattern, so only a line naming exactly the ref is the branch.
        return any(line.split()[-1:] == [ref] for line in self._git(clone, "ls-remote", "origin", ref).splitlines())

    def release(self, environment_id: str) -> None:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", environment_id):
            return
        env = self._root / environment_id
        if (env / _MANAGED).exists():
            (env / _ACTIVE).unlink(missing_ok=True)

    def require_held(self, environment_id: str) -> dict[Path, tuple[int, int]]:
        held = self._held_ids() if self._held_ids else None
        active = (self._root / environment_id / _ACTIVE).is_file() if held is None else environment_id in held
        if not active:
            raise RuntimeError(f"{environment_id}: environment not held")
        return check_manifest.validate(self._root / environment_id, self.inspection)

    def repos(self, environment_id: str) -> list[RepoBinding]:
        env = self._root / environment_id
        if env.name != environment_id or not (env / _MANAGED).is_file():
            return []
        if self._held_ids is not None and environment_id not in self._held_ids():
            return []
        if self._held_ids is None and not (env / _ACTIVE).is_file():
            return []
        try:
            recorded = as_list(json.loads(self._manifest_path(env).read_text()))
        except (OSError, ValueError):
            return []
        if recorded is None:
            return []
        bindings: list[RepoBinding] = []
        for entry in recorded:
            repo = as_table(entry)
            if repo is None:
                continue
            name, url = repo.get("name"), repo.get("url")
            if (
                isinstance(name, str)
                and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", name)
                and isinstance(url, str)
                and (env / name).is_dir()
            ):
                bindings.append(RepoBinding(environment_id, name, name, url))
        return bindings

    def spawn_root(self) -> str:
        # Each worker runs in its acquired workdir, away from the shared clones.
        return ""

    def capacity(self) -> int:
        return self._cap

    def claim_limit(self) -> int:
        return 1

    def pool(self) -> tuple[str, ...]:
        return ()

    def environment_workdirs(self) -> dict[str, str]:
        return {env.name: str(env) for env in self._environments()}


_workspace_provider_conforms: type[IWorkspaceProvider] = BasicWorkspaceProvider
