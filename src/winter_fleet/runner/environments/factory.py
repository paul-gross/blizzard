"""Workspace-binding selection: the one place a ``workspace_provider`` name is read.

A name→builder registry shared by the runner's two composition roots."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from winter_fleet.foundation.roles import domain_model
from winter_fleet.runner.environments.provider import IWorkspaceProvider, WorkspaceRepo
from winter_fleet.runner.process.child_env import IToolProfile
from winter_fleet.runner.process.child_processes import IChildProcesses

if TYPE_CHECKING:
    from winter_fleet.runner.environments.checks import ICheckInspection
    from winter_fleet.runner.environments.internal.winter_commands import WinterCommands


@domain_model
@dataclass(frozen=True)
class WorkspaceSettings:
    """What a workspace binding is built from: the ``provider`` name, the runner ``root``, the
    authored and the resolved workspace roots, the ``repos`` an environment holds, the
    ``max_environments`` cap, the ``base_branch``, the ``env_pool`` of named environments, and the timeouts on its
    ``git`` calls (``None`` keeps the provider's own) and ``winter`` calls."""

    provider: str
    root: Path
    workspace_root: str
    effective_workspace_root: str
    repos: tuple[WorkspaceRepo, ...]
    max_environments: int
    base_branch: str
    env_pool: tuple[str, ...]
    git_timeout_seconds: float | None
    winter_timeout_seconds: float


@dataclass(frozen=True)
class WorkspaceLaunch:
    """How a workspace binding launches its ``git`` and ``winter`` children: the runner's launch seam under its tool
    profile."""

    children: IChildProcesses
    env: IToolProfile


type HeldIds = Callable[[], list[str]] | None
type WorkspaceProviderBuilder = Callable[[WorkspaceSettings, HeldIds, WorkspaceLaunch], IWorkspaceProvider]


def check_inspection(launch: WorkspaceLaunch, *, git_timeout: float | None = None) -> ICheckInspection:
    from winter_fleet.runner.environments.internal.check_inspection import LocalCheckInspection
    from winter_fleet.runner.environments.internal.git import ENV_GIT_TIMEOUT

    return LocalCheckInspection(launch, git_timeout=ENV_GIT_TIMEOUT if git_timeout is None else git_timeout)


def _build_basic(settings: WorkspaceSettings, held_ids: HeldIds, launch: WorkspaceLaunch) -> IWorkspaceProvider:
    # Imported at build time: a binding loads only once it is the one selected.
    from winter_fleet.runner.environments.internal.basic_provider import CLONE_TIMEOUT, BasicWorkspaceProvider
    from winter_fleet.runner.environments.internal.git import SubprocessEnvGit

    timeout = settings.git_timeout_seconds
    return BasicWorkspaceProvider(
        settings.effective_workspace_root,
        repos=settings.repos,
        max_environments=settings.max_environments,
        base_branch=settings.base_branch,
        held_ids=held_ids,
        inspection=check_inspection(launch, git_timeout=timeout),
        git=SubprocessEnvGit(
            children=launch.children, env=launch.env, timeout=CLONE_TIMEOUT if timeout is None else timeout
        ),
    )


def _build_winter(settings: WorkspaceSettings, held_ids: HeldIds, launch: WorkspaceLaunch) -> IWorkspaceProvider:
    from winter_fleet.runner.environments.internal.winter_commands import WINTER

    return _winter_binding(settings, held_ids, launch, commands=WINTER, vendored=True)


def _build_winter_workspace(
    settings: WorkspaceSettings, held_ids: HeldIds, launch: WorkspaceLaunch
) -> IWorkspaceProvider:
    from winter_fleet.runner.environments.internal.winter_commands import WINTER_WORKSPACE

    # A workspace can vendor the Python CLI and use the Rust one, so what it vendors never runs here.
    return _winter_binding(settings, held_ids, launch, commands=WINTER_WORKSPACE, vendored=False)


def _winter_binding(
    settings: WorkspaceSettings,
    held_ids: HeldIds,
    launch: WorkspaceLaunch,
    *,
    commands: WinterCommands,
    vendored: bool,
) -> IWorkspaceProvider:
    from winter_fleet.runner.environments.internal.git import ENV_GIT_TIMEOUT, SubprocessEnvGit
    from winter_fleet.runner.environments.internal.winter_cli import SubprocessWinterCli
    from winter_fleet.runner.environments.internal.winter_provider import WinterWorkspaceProvider

    timeout = settings.git_timeout_seconds
    return WinterWorkspaceProvider(
        settings.workspace_root or str(settings.root),
        env_pool=settings.env_pool,
        base_branch=settings.base_branch,
        spawn_root=settings.workspace_root,
        held_ids=held_ids,
        inspection=check_inspection(launch, git_timeout=timeout),
        winter=SubprocessWinterCli(
            children=launch.children, env=launch.env, timeout=settings.winter_timeout_seconds, vendored=vendored
        ),
        commands=commands,
        git=SubprocessEnvGit(
            children=launch.children, env=launch.env, timeout=ENV_GIT_TIMEOUT if timeout is None else timeout
        ),
    )


WORKSPACE_PROVIDERS: Mapping[str, WorkspaceProviderBuilder] = {
    "basic": _build_basic,
    "winter": _build_winter,
    "winter-workspace": _build_winter_workspace,
}


def build_workspace_provider(
    settings: WorkspaceSettings, *, launch: WorkspaceLaunch, held_ids: HeldIds = None
) -> IWorkspaceProvider:
    provider = WORKSPACE_PROVIDERS[settings.provider](settings, held_ids, launch)
    if provider.claim_limit() > 1 and not provider.spawn_root():
        raise ValueError("a workspace with a per-claim limit greater than one requires a shared spawn root")
    return provider
