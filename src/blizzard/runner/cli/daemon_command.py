"""Selected daemon-client command's validated collaborator scope."""

import click

from blizzard.cli import command_root
from blizzard.cli import wiring as shared
from blizzard.cli.collaborators import CliCollaborators
from blizzard.cli.operator_trace import OperatorTrace
from blizzard.foundation.registry.scopes import ScopeValues, supply
from blizzard.runner.cli import daemon_wiring
from blizzard.runner.cli.command_base import SelectedCommand
from blizzard.runner.cli.daemon import DaemonTarget


class ContainerDaemonCommand(SelectedCommand):
    """A verb that reaches a running host only through its local API. Its ``--dir`` and ``--runner-url`` parameters,
    and ``--runner`` where it has one, name the target its door opens."""

    def areas(self) -> list[command_root.Area]:
        return [*super().areas(), daemon_wiring.register]

    def values(self, ctx: click.Context) -> ScopeValues:
        carrier = CliCollaborators.of(ctx)
        target = DaemonTarget(ctx.params["directory"], ctx.params["runner_url"], ctx.params.get("runner"))
        return ScopeValues(
            (
                supply(shared.CLIENT_FACTORY, carrier.client_factory),
                supply(shared.TRACE_HEADERS, OperatorTrace.source(ctx)),
                supply(shared.WALL_CLOCK, carrier.wall_clock),
                supply(shared.MONOTONIC_CLOCK, carrier.monotonic_clock),
                supply(daemon_wiring.TARGET, target),
            )
        )
