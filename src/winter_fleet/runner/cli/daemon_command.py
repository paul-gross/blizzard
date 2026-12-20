"""Selected daemon-client command's validated collaborator scope."""

from typing import Any

import click

from winter_fleet.cli import command_root
from winter_fleet.cli import wiring as shared
from winter_fleet.cli.collaborators import CliCollaborators
from winter_fleet.cli.operator_trace import OperatorTrace
from winter_fleet.foundation.registry.scopes import ScopeValues, supply
from winter_fleet.runner.cli import daemon_wiring
from winter_fleet.runner.cli.command_base import SelectedCommand
from winter_fleet.runner.cli.daemon import RUNNER_HELP, DaemonTarget
from winter_fleet.runner.cli.env import DEFAULT_DIR, ENV_LOCAL_API_URL, ENV_RUNNER_DIR


class ContainerDaemonCommand(SelectedCommand):
    """A verb that reaches a running host only through its local API. It declares the ``--dir`` and ``--runner-url``
    options naming the target its door opens, after the verb's own, and ``--runner`` unless ``runner`` is false."""

    def __init__(self, *args: Any, runner: bool = True, **kwargs: Any) -> None:
        target = [
            click.Option(
                ["--dir", "directory"],
                default=DEFAULT_DIR,
                envvar=ENV_RUNNER_DIR,
                help="Runner runtime directory (overrides $BZ_RUNNER_DIR).",
            ),
            click.Option(
                ["--runner-url", "runner_url"],
                default=None,
                envvar=ENV_LOCAL_API_URL,
                help="Runner local API over TCP (overrides $BZ_RUNNER_URL).",
            ),
        ]
        if runner:
            target.append(click.Option(["--runner", "runner"], default=None, help=RUNNER_HELP))
        kwargs["params"] = [*(kwargs.get("params") or []), *target]
        super().__init__(*args, **kwargs)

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
