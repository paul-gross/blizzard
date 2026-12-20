"""``runner-names`` on a stopped host: the names its store holds, read through the host command root."""

# exemplar: bzh:dependency-injection — the verb passes its area to the shared root and borrows the carrier's clock.

from __future__ import annotations

import os
from typing import cast

import click

from exemplar.runner.cli import runner_names_wiring
from exemplar.runner.cli.runner_names_wiring import StoredNames
from winter_fleet.cli.collaborators import CliCollaborators
from winter_fleet.runner.cli.host_command_root import host_command_root
from winter_fleet.runner.host_config import HostConfig


def stored_names(ctx: click.Context, config: HostConfig) -> list[str]:
    """The names the stopped host's store records for its runners."""
    with host_command_root(
        config,
        clock=CliCollaborators.of(ctx).wall_clock,
        environ=os.environ,
        areas=(runner_names_wiring.register,),
        collaborators={"names": StoredNames},
    ) as opened:
        return cast(StoredNames, opened["names"]).names()
