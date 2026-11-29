"""Selected worker command's validated collaborator scope."""

from typing import Any

import click

from blizzard.cli import command_root
from blizzard.cli import wiring as shared
from blizzard.cli.collaborators import CliCollaborators
from blizzard.foundation.registry.scopes import ScopeValues, supply
from blizzard.runner.cli import wiring
from blizzard.runner.cli.command_base import SelectedCommand
from blizzard.runner.cli.worker_call import WorkerPolicy, WorkerSession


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
