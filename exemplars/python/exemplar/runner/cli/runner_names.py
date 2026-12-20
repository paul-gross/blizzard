"""A dual-mode verb naming the host's runners: through a running host's routes, else from its stopped store."""

# exemplar: bzh:dependency-injection — the client path loads no store; the stopped path loads once no host answers.

from __future__ import annotations

import click
from pydantic import TypeAdapter

from winter_fleet.runner.cli.daemon import Door, RunnerDaemon, host_answers
from winter_fleet.runner.cli.directory import load_host
from winter_fleet.wire.runner_host import HostRunnerListResponse


@click.command("runner-names")
@click.option("--dir", "directory", required=True, help="Host directory.")
@click.pass_context
def runner_names(ctx: click.Context, directory: str) -> None:
    """Name the host's runners, through the host serving the directory or from its stopped store."""
    config = load_host(directory)
    door = Door.of(ctx)
    if host_answers(config.layout.socket_path, door):
        with RunnerDaemon.reach("runner-names", directory, None, door) as daemon:
            _, answer = daemon.decode_answer(
                daemon.get_from_host("/api/host/runners"), TypeAdapter(HostRunnerListResponse)
            )
        names = [item.name for item in answer.items]
    else:
        from exemplar.runner.cli.runner_names_stopped import stored_names

        names = stored_names(ctx, config)
    for name in names:
        click.echo(name)
