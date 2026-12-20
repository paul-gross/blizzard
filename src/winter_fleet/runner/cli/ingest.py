"""``winter-fleet runner ingest`` — take one runner in from another store, under this host's own credential."""

from __future__ import annotations

import os
from pathlib import Path

import click

from winter_fleet.cli.collaborators import CliCollaborators
from winter_fleet.foundation.store.migrations import StoreBelowFloorError
from winter_fleet.runner.cli.daemon import Door, daemon_holding
from winter_fleet.runner.cli.directory import load_host
from winter_fleet.runner.cli.runners import DIR_OPTION
from winter_fleet.runner.cli.runtime import InitCollaborators
from winter_fleet.runner.cli.store_file_roots import ingest_root
from winter_fleet.runner.config_table import ConfigError
from winter_fleet.runner.runner_ingest import IngestOptions
from winter_fleet.runner.transfer.ingest import IngestRequest
from winter_fleet.runner.transfer.refusals import IngestRefused


@click.command("ingest")
@click.argument("source", type=click.Path(path_type=Path))
@DIR_OPTION
@click.option("--runner", "runner", required=True, help="The runner to take in, by name or id.")
@click.option(
    "--workspace-id",
    "workspace_id",
    default=None,
    help="The new id the runner's workspace takes here, when this host gives its id to another workspace.",
)
@click.pass_context
def ingest(ctx: click.Context, source: Path, directory: str, runner: str, workspace_id: str | None) -> None:
    """Move one runner from SOURCE — another host's directory, a `store reset --runner` archive, or a runner directory
    that has not graduated — into this host:
    its rows, its workspace, subscription and `[[runner]]` where this host lacks them, and its token; then delete its
    rows from SOURCE, moving a source left with no runner aside. An archive's `[[runner]]` and token must already be
    here. Refused while either host runs, or the hub does not hold the runner under this host; a re-run completes an
    interrupted ingest."""
    config = load_host(directory)
    door = Door.of(ctx)
    collaborators = InitCollaborators.of(ctx)
    options = IngestOptions(
        holder=lambda sock: daemon_holding(sock, door), migrations=collaborators.store_migrations, environ=os.environ
    )
    with (
        collaborators.host_clients(config.hub_url) as host_clients,
        ingest_root(
            config,
            host_clients(config.host_token.value),
            options,
            clock=CliCollaborators.of(ctx).wall_clock,
            owner=ctx.command_path,
        ) as service,
    ):
        try:
            outcome = service.run(IngestRequest(source=source, runner=runner, workspace_id=workspace_id))
        except (IngestRefused, StoreBelowFloorError) as exc:
            raise click.ClickException(str(exc)) from exc
        except ConfigError as exc:
            raise click.ClickException(f"cannot ingest runner {runner}: {exc}") from exc
    verb = "completed the ingest of" if outcome.resumed else "ingested"
    click.echo(f"{verb} runner {outcome.runner_name} ({outcome.runner_id}) from {source} into {config.root}")
    for moved in outcome.set_aside:
        click.echo(f"set aside {moved}")
