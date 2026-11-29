"""A daemon-client command listing the leases a running host holds."""

# exemplar: bzh:dependency-injection — the verb opens the door its command borrowed the target and client factory for.

from __future__ import annotations

import click
from pydantic import TypeAdapter

from blizzard.runner.cli.daemon import DaemonDoor, runner_option
from blizzard.runner.cli.daemon_command import ContainerDaemonCommand
from blizzard.runner.cli.env import DEFAULT_DIR, ENV_LOCAL_API_URL, ENV_RUNNER_DIR
from blizzard.wire.lease import LeaseListResponse


@click.command(cls=ContainerDaemonCommand, collaborators={"door": DaemonDoor})
@click.option("--dir", "directory", default=DEFAULT_DIR, envvar=ENV_RUNNER_DIR, help="Runner runtime directory.")
@click.option("--runner-url", default=None, envvar=ENV_LOCAL_API_URL, help="Runner local API over TCP.")
@runner_option
def leases(directory: str, runner_url: str | None, runner: str | None, door: DaemonDoor) -> None:
    """List this runner's leases."""
    with door("leases") as daemon:
        _, answer = daemon.decode_answer(daemon.get("/api/leases"), TypeAdapter(LeaseListResponse))
    for lease in answer.items:
        click.echo(f"{lease.lease_id}  chunk={lease.chunk_id}")
