"""An offline verb reading a stopped host store through the runner's local root."""

# exemplar: bzh:dependency-injection — the verb passes its area to the production root, which it does not edit.

from __future__ import annotations

from typing import cast

import click

from exemplar.runner.cli import offline_wiring
from exemplar.runner.cli.offline_wiring import RunnerRoster
from winter_fleet.runner.cli.directory import load_host
from winter_fleet.runner.cli.local_root import local_root


@click.command("named-runners")
@click.option("--dir", "directory", required=True, help="Host directory whose stopped store to read.")
def named_runners(directory: str) -> None:
    """List the runners a stopped store names."""
    with local_root(
        load_host(directory).host_view(),
        owner="named-runners",
        areas=(offline_wiring.register,),
        collaborators={"roster": RunnerRoster},
    ) as resolved:
        cast("RunnerRoster", resolved["roster"]).show()
