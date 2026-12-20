"""Release held environments under the host workspace locks."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import ExitStack
from typing import Protocol

from winter_fleet.runner.environments.repository import EnvBinding, HostEnvBinding, IReadEnvironmentRepository
from winter_fleet.runner.environments.workspaces import IWorkspaceAcquisition
from winter_fleet.runner.hub.identity import ICurrentRunnerIdentity
from winter_fleet.runner.lifecycle.env_release import EnvironmentRelease
from winter_fleet.runner.lifecycle.registration import registered_runner_id


class GuardedReleaseAudit(Protocol):
    def held_workspace_bindings_with_runner(self, workspace_id: str) -> list[HostEnvBinding]: ...


def release_held(
    chunk_id: str,
    *,
    environments: IReadEnvironmentRepository,
    workspaces: IWorkspaceAcquisition,
    audit: GuardedReleaseAudit,
    identity: ICurrentRunnerIdentity,
    release: EnvironmentRelease,
    may_release: Callable[[list[EnvBinding]], bool] | None = None,
) -> bool:
    """Return false without mutation when identity or any workspace lock is unavailable."""
    runner_id = registered_runner_id(identity)
    if runner_id is None:
        return False
    bindings = environments.bindings_for_chunk(chunk_id)
    if any(binding.workspace_id is None for binding in bindings):
        return False
    workspace_ids = sorted({binding.workspace_id for binding in bindings if binding.workspace_id is not None})
    with ExitStack() as locks:
        for workspace_id in workspace_ids:
            if not locks.enter_context(workspaces.try_acquisition_lock(workspace_id)):
                return False
        current = environments.bindings_for_chunk(chunk_id)
        if any(binding.workspace_id is None for binding in current) or {
            binding.workspace_id for binding in current
        } != set(workspace_ids):
            return False
        if any(workspaces.provider(workspace_id) is None for workspace_id in workspace_ids):
            return False
        if may_release is not None and not may_release(current):
            return False
        held_elsewhere = frozenset(
            row.binding.environment_id
            for workspace_id in workspace_ids
            for row in audit.held_workspace_bindings_with_runner(workspace_id)
            if row.runner_id != runner_id or row.binding.chunk_id != chunk_id
        )
        release.release_chunk(chunk_id, held_elsewhere=held_elsewhere)
    return True
