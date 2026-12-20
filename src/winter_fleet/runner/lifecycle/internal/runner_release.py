"""The provider of a runner child's environment release, over its registered environment store."""

from __future__ import annotations

from winter_fleet.foundation.clock import IClock
from winter_fleet.runner.environments.repository import IWriteEnvironmentRepository
from winter_fleet.runner.environments.workspaces import HostWorkspaces
from winter_fleet.runner.events.publisher import IRunnerEventPublisher
from winter_fleet.runner.lifecycle.env_release import EnvironmentRelease


def environment_release(
    environments: IWriteEnvironmentRepository,
    clock: IClock,
    workspaces: HostWorkspaces,
    events: IRunnerEventPublisher | None,
) -> EnvironmentRelease:
    return EnvironmentRelease(environments=environments, clock=clock, workspaces=workspaces, events=events)
