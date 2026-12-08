"""``blizzard runner tick`` — one pass of a host's runner: stepped on the host serving the directory over its socket,
else run here on a host of one (:mod:`blizzard.runner.cli.tick_stopped`, imported only then)."""

from __future__ import annotations

from http import HTTPStatus
from pathlib import Path

import click
from pydantic import TypeAdapter

from blizzard.foundation.sweep_passes import SweepPassOutcome
from blizzard.runner.cli.daemon import Door, RunnerDaemon, host_answers, runner_option
from blizzard.runner.cli.env import DEFAULT_DIR, ENV_RUNNER_DIR
from blizzard.runner.host_layout import HostLayout
from blizzard.wire.tick_passes import TickPassResponse


@click.command("tick")
@click.option(
    "--dir",
    "directory",
    default=DEFAULT_DIR,
    envvar=ENV_RUNNER_DIR,
    help="Host directory (overrides $BZ_RUNNER_DIR).",
)
@runner_option
@click.option(
    "--host",
    "host_pass",
    is_flag=True,
    help="Run the host-wide pass of a running host instead of a runner's; refused when no host is running.",
)
@click.pass_context
def tick_cmd(ctx: click.Context, directory: str, runner: str | None, host_pass: bool) -> None:
    """Run one pass of the host's runner against the live hub and workspace, then exit.

    While a host serves the directory, the pass is stepped on that host over its socket, by the runner --runner
    names or the host's only one; --host steps the host-wide pass instead. Exits 0 only when the pass completed.
    With no host serving, the pass runs here: refused on a store revision mismatch, like ``host``, while another
    process holds the directory, or while any of the host's runners is halted."""
    if host_pass and runner is not None:
        raise click.UsageError("--host and --runner are mutually exclusive: --host steps the host, not a runner")
    door = Door.of(ctx)
    if host_answers(HostLayout(Path(directory)).socket_path, door):
        _tick_running_host(directory, door, runner, host_pass)
        return
    if host_pass:
        raise click.ClickException(f"no host is serving {directory}, so there is no host pass to run")
    from blizzard.runner.cli.tick_stopped import tick_stopped_host

    tick_stopped_host(ctx, directory, door, runner)
    click.echo("tick complete")


def _tick_running_host(directory: str, door: Door, runner: str | None, host_pass: bool) -> None:
    """Step one pass on the host serving ``directory``: the host-wide one, or the selected runner's. Exits 1 on any
    outcome but ``completed``."""
    with RunnerDaemon.reach("tick", directory, None, door, runner) as daemon:
        response = daemon.send_to_host("post", "/api/host/ticks") if host_pass else daemon.send("post", "/api/ticks")
    if response.status_code == HTTPStatus.CONFLICT:
        raise click.ClickException("tick: a pass is already in progress on the host, so none was started")
    if response.status_code != HTTPStatus.OK:
        raise click.ClickException(f"tick: the host refused the pass ({response.status_code}): {response.text}")
    _, answer = daemon.decode_answer(response, TypeAdapter(TickPassResponse))
    if answer.outcome != SweepPassOutcome.COMPLETED:
        raise click.ClickException(f"tick {answer.outcome}: {answer.error or 'no reason reported'}")
    click.echo("tick complete")
