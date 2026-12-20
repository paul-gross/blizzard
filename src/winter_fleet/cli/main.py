"""The root command groups.

``winter-fleet`` runs and maintains the services on this machine. ``blizzard`` is its old name, which also carries the
client commands ``winter hub`` and ``winter runner`` took over; ``blizzard-hub`` and ``blizzard-runner`` are its two
subgroups. A ``hub`` or ``runner`` run bare starts its daemon."""

from __future__ import annotations

import click

from winter_fleet import __version__
from winter_fleet.cli.lazy_group import LazyGroup

_DEV = "winter_fleet.cli.dev:dev"


# Each target loads only when run, so `winter-fleet runner <verb>` never imports the hub.
@click.group(
    "winter-fleet",
    cls=LazyGroup,
    lazy={"hub": "winter_fleet.hub.cli:services", "runner": "winter_fleet.runner.cli:services", "dev": _DEV},
)
@click.version_option(__version__, prog_name="winter-fleet")
def services() -> None:
    """Run and maintain the Winter Fleet hub and runner."""


@click.group(
    cls=LazyGroup, lazy={"hub": "winter_fleet.hub.cli:hub", "runner": "winter_fleet.runner.cli:runner", "dev": _DEV}
)
@click.version_option(__version__, prog_name="blizzard")
@click.pass_context
def blizzard(ctx: click.Context) -> None:
    """Orchestrate autonomous fleets of coding agents. Deprecated: use `winter-fleet`, `winter hub` or `winter
    runner`."""
    # `hub` and `runner` name their replacement themselves; `dev` is a plain group.
    if ctx.invoked_subcommand == "dev":
        click.echo("`blizzard dev` is deprecated. Use `winter-fleet dev`.", err=True)


if __name__ == "__main__":
    services()
