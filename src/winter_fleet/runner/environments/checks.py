"""Check selection uses the acquired workdir and a full forge endpoint, never an agent spawn root."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import Protocol
from urllib.parse import urlsplit

from winter_fleet.foundation.roles import domain_model
from winter_fleet.runner.environments.provider import RepoBinding, WorktreeTarget
from winter_fleet.runner.process.check_supervisor import CheckSupervisor, CleanupUnproven
from winter_fleet.runner.process.check_tail import CapturedExit
from winter_fleet.runner.process.child_env import IToolProfile


@domain_model
@dataclass(frozen=True)
class CheckTarget:
    worktree: WorktreeTarget
    origins: tuple[str, ...]


class _Binding(Protocol):
    @property
    def inspection(self) -> ICheckInspection: ...
    def require_held(self, environment_id: str) -> dict[Path, tuple[int, int]] | None: ...
    def pin_root(self, environment_id: str, target: CheckTarget | None, root: Path, info: tuple[int, int]) -> None: ...
    def quarantine(self, environment_id: str) -> None: ...
    def environment_workdirs(self) -> dict[str, str]: ...
    def repos(self, environment_id: str) -> list[RepoBinding]: ...


class ICheckInspection(Protocol):
    """Read-only evidence from the local filesystem and Git."""

    profile: IToolProfile

    def directory(self, path: Path) -> tuple[int, int]: ...
    def verify_workspace(self, root: Path, acquired: str) -> None: ...
    def git(self, root: Path, *args: str) -> str: ...


type _Endpoint = tuple[str, str, int, str]
_OID = re.compile(r"[a-f0-9]{40}(?:[a-f0-9]{24})?")


def _endpoint(url: str) -> _Endpoint | None:
    if any(c.isspace() for c in url) or "?" in url or "#" in url:
        return None
    if "://" not in url:
        match = re.fullmatch(r"((?:[^@/:]+@)?[^@/:]+):(.+)", url)
        if not match:
            return None
        url = f"ssh://{match[1]}/{match[2].removeprefix('/')}"
    try:
        parsed = urlsplit(url)
        default = {"https": 443, "ssh": 22}.get(parsed.scheme)
        if not default or not parsed.hostname or parsed.port == 0:
            return None
        path = parsed.path.removesuffix(".git")
        if any(part in ("", ".", "..") for part in path.split("/")[1:]) or not path:
            return None
        return parsed.scheme, parsed.hostname, parsed.port or default, path
    except ValueError:
        return None


def _resolve(provider: _Binding, environment_id: str, target: CheckTarget | None) -> tuple[Path, tuple[int, int]]:
    workdir = provider.environment_workdirs().get(environment_id)
    if not workdir:
        raise RuntimeError(f"{environment_id}: missing check environment")
    root = Path(workdir).absolute()
    inspection = provider.inspection
    workspace = inspection.directory(root)
    acquired = provider.require_held(environment_id)
    if acquired is not None and acquired.get(root) != workspace:
        raise RuntimeError(f"{root.name}: check binding replaced")
    provider.pin_root(environment_id, None, root, workspace)
    if target is None:
        return root, workspace
    name = target.worktree.repository_slug
    permitted = {_endpoint(url) for url in target.origins}
    if not permitted or None in permitted:
        raise RuntimeError(f"{name}: invalid configured origin")
    matches = [
        repo
        for repo in provider.repos(environment_id)
        if repo.environment_id == environment_id and _endpoint(repo.origin_url) in permitted
    ]
    if len(matches) != 1:
        raise RuntimeError(f"{name}: missing or ambiguous origin binding")
    relative = Path(matches[0].relpath)
    repo = root / relative
    if relative.is_absolute() or ".." in relative.parts:
        raise RuntimeError(f"{name}: invalid repository path")
    identity = inspection.directory(repo)
    if acquired is not None and acquired.get(repo) != identity:
        raise RuntimeError(f"{repo.name}: check binding replaced")
    if inspection.git(repo, "rev-parse", "--show-toplevel") != str(repo):
        raise RuntimeError(f"{name}: not the bound Git worktree root")
    if _endpoint(inspection.git(repo, "remote", "get-url", "--all", "origin")) not in permitted:
        raise RuntimeError(f"{name}: live origin mismatch")
    provider.pin_root(environment_id, target, repo, identity)
    return repo, identity


def check_root(
    provider: _Binding, environment_id: str, target: CheckTarget | None, *, acquired: str | None = None
) -> Path:
    root, _ = _resolve(provider, environment_id, target)
    if acquired is not None:
        provider.inspection.verify_workspace(root, acquired)
    return root


def changed(provider: _Binding, environment_id: str, target: CheckTarget) -> bool:
    repo = check_root(provider, environment_id, target)
    git = provider.inspection.git
    ref = f"refs/remotes/origin/{target.worktree.base_branch}"
    git(repo, "check-ref-format", ref)
    if git(repo, "rev-parse", "--is-shallow-repository") != "false":
        raise RuntimeError(f"{repo.name}: indeterminate shallow history")
    head = git(repo, "rev-parse", "--verify", "HEAD^{commit}")
    base = git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}")
    exact = git(repo, "show-ref", "--verify", "--hash", ref)
    if not _OID.fullmatch(head) or not _OID.fullmatch(base) or exact != base:
        raise RuntimeError(f"{repo.name}: cannot verify HEAD and base commits")
    ahead = git(repo, "rev-list", "--max-count=1", f"{base}..HEAD")
    status = git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=normal", "--ignore-submodules=none")
    if (ahead and not _OID.fullmatch(ahead)) or (status and not status.endswith("\0")):
        raise RuntimeError(f"{repo.name}: incomplete Git inspection")
    return bool(ahead or status)


def run_check(
    provider: _Binding,
    environment_id: str,
    target: CheckTarget | None,
    command: str,
    timeout_seconds: int,
    cancel: Event,
    supervisor: CheckSupervisor,
) -> CapturedExit:
    root, info = _resolve(provider, environment_id, target)
    try:
        return supervisor.run(root, command, timeout_seconds, cancel, info)
    except CleanupUnproven:
        provider.quarantine(environment_id)
        raise


class CheckOperations:
    """The provider retains directory identities for the duration of the hold."""

    def __init__(self, inspection: ICheckInspection | None = None) -> None:
        self._inspection = inspection
        self._pins: dict[tuple[str, str | None], tuple[Path, int, int]] = {}
        self._quarantined: set[str] = set()

    def check_profile(self) -> IToolProfile | None:
        return self._inspection.profile if self._inspection is not None else None

    @property
    def inspection(self) -> ICheckInspection:
        return self._required_inspection()

    def _required_inspection(self) -> ICheckInspection:
        if self._inspection is None:
            raise RuntimeError("check inspection unavailable")
        return self._inspection

    def require_held(self, environment_id: str) -> dict[Path, tuple[int, int]] | None:
        """Providers with a local ownership authority return their verified acquisition identities."""
        return None

    def reset_checks(self, environment_id: str) -> None:
        for key in tuple(self._pins):
            if key[0] == environment_id:
                self._pins.pop(key, None)

    def quarantine(self, environment_id: str) -> None:
        self._quarantined.add(environment_id)

    def pin_root(self, environment_id: str, target: CheckTarget | None, root: Path, info: tuple[int, int]) -> None:
        if environment_id in self._quarantined:
            raise CleanupUnproven(f"{environment_id}: check binding quarantined")
        identity = (root, *info)
        key = (environment_id, target.worktree.repository_id if target else None)
        if self._pins.setdefault(key, identity) != identity:
            raise RuntimeError(f"{root.name}: check binding replaced")

    check_root = check_root
    changed = changed
    run_check = run_check
