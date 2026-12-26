"""The stdio endpoint started by a sentinel harness."""

import os

import click

from winter_fleet.runner.cli.children import RunnerCliCollaborators
from winter_fleet.runner.sentinels.tool_server import ToolServer


@click.command(hidden=True)
@click.pass_context
def sentinel_tool(ctx: click.Context) -> None:
    """Serve the sentinel's winter tool over standard input and output."""
    services = RunnerCliCollaborators.of(ctx)
    ToolServer(
        os.environ["WR_SENTINEL_SOCKET"], os.environ["WR_SENTINEL_SECRET"], services.wall_clock, services.children
    ).serve()
