"""Selected worker command's validated collaborator scope."""

from typing import Any

import click

from winter_fleet.cli import command_root
from winter_fleet.cli import wiring as shared
from winter_fleet.cli.collaborators import CliCollaborators
from winter_fleet.foundation.registry.scopes import ScopeValues, supply
from winter_fleet.runner.cli import wiring
from winter_fleet.runner.cli.command_base import SelectedCommand
from winter_fleet.runner.cli.worker_call import WorkerPolicy, WorkerSession


class ContainerWorkerCommand(SelectedCommand):
    def __init__(self, *args: Any, policy: WorkerPolicy, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.policy = policy

    def areas(self) -> list[command_root.Area]:
        return [*super().areas(), wiring.register]

    def values(self, ctx: click.Context) -> ScopeValues:
        return ScopeValues(
            (
                supply(shared.CLIENT_FACTORY, CliCollaborators.of(ctx).client_factory),
                supply(shared.TRACE_HEADERS, WorkerSession.from_context(ctx)),
                supply(wiring.SESSION, WorkerSession.from_context(ctx)),
                supply(wiring.POLICY, self.policy),
            )
        )
