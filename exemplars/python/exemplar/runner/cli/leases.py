"""A daemon-client command listing the leases a running host holds."""

# exemplar: bzh:dependency-injection — the verb opens the door its command borrowed the target and client factory for.

from __future__ import annotations

import click
from pydantic import TypeAdapter

from winter_fleet.runner.cli.daemon import DaemonDoor
from winter_fleet.runner.cli.daemon_command import ContainerDaemonCommand
from winter_fleet.wire.lease import LeaseListResponse


@click.command(cls=ContainerDaemonCommand, collaborators={"door": DaemonDoor})
def leases(directory: str, runner_url: str | None, runner: str | None, door: DaemonDoor) -> None:
    """List this runner's leases."""
    with door("leases") as daemon:
        _, answer = daemon.decode_answer(daemon.get("/api/leases"), TypeAdapter(LeaseListResponse))
    for lease in answer.items:
        click.echo(f"{lease.lease_id}  chunk={lease.chunk_id}")
