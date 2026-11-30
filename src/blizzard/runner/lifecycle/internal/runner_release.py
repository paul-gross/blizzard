"""The provider of a runner child's environment release, over its registered environment store."""

from __future__ import annotations

from blizzard.foundation.clock import IClock
from blizzard.runner.environments.repository import IWriteEnvironmentRepository
from blizzard.runner.environments.workspaces import HostWorkspaces
from blizzard.runner.events.publisher import IRunnerEventPublisher
from blizzard.runner.lifecycle.env_release import EnvironmentRelease


def environment_release(
    environments: IWriteEnvironmentRepository,
    clock: IClock,
    workspaces: HostWorkspaces,
    events: IRunnerEventPublisher | None,
) -> EnvironmentRelease:
    return EnvironmentRelease(environments=environments, clock=clock, workspaces=workspaces, events=events)
