"""``winter-fleet runner store reset`` — move the host's store aside and start a fresh one, or extract one runner's rows
into an archive store, while the host is down."""

from __future__ import annotations

from pathlib import Path

import click

from winter_fleet.cli.collaborators import CliCollaborators
from winter_fleet.cli.config_inputs import packaged_flag_registry, strict_config
from winter_fleet.cli.runtime import click_exception_on
from winter_fleet.foundation.setting_names import RUNNER_STRICT_CONFIG
from winter_fleet.runner.cli.daemon import Door
from winter_fleet.runner.cli.env import DEFAULT_DIR, ENV_RUNNER_DIR
from winter_fleet.runner.cli.host_directories import HostDirectoryCarrier
from winter_fleet.runner.cli.runtime import InitCollaborators
from winter_fleet.runner.cli.store_file_roots import reset_root
from winter_fleet.runner.config_table import ConfigError
from winter_fleet.runner.runtime import StoreResetRefused


@click.group("store")
def store_group() -> None:
    """Administer the host's local store while the host is down."""


@store_group.command("reset")
@click.argument("directory", default=DEFAULT_DIR, envvar=ENV_RUNNER_DIR)
@click.option(
    "--runner",
    "runner",
    default=None,
    help="Reset only this runner, by name or id: its rows move to an archive store beside the host's.",
)
@click.pass_context
def reset(ctx: click.Context, directory: str, runner: str | None) -> None:
    """Move the store under DIRECTORY aside under a timestamped name, then migrate a fresh one; nothing is deleted.

    With --runner, that runner's rows move to an archive store beside the host's, which `runner ingest` takes back,
    and its outbox counters stay. Refused while the host holds the directory or a pre-host daemon answers on its
    socket, and for a store that is not a SQLite file. DIRECTORY defaults to $WR_DIR, then the cwd."""
    root = Path(directory)
    clock = CliCollaborators.of(ctx).wall_clock
    carrier = HostDirectoryCarrier(
        Door.of(ctx),
        packaged_flag_registry(),
        strict_config(RUNNER_STRICT_CONFIG),
        InitCollaborators.of(ctx).store_migrations,
    )
    with reset_root(carrier, clock=clock, owner=ctx.command_path) as (directories, rows):
        runtime = directories.of(root)
        if runner is not None:
            with click_exception_on(ConfigError, StoreResetRefused):
                archived = runtime.reset_runner(runner, now=clock.now(), rows=rows)
            click.echo(f"archived runner {runner} ({archived.runner_id}) to {archived.archive}")
            click.echo(f"its rows are gone from the store at {root}; its outbox counters stay")
            return
        with click_exception_on(ConfigError, StoreResetRefused):
            aside = runtime.reset_store(now=clock.now())
    for path in aside.moved:
        click.echo(f"set aside {path}")
    click.echo(f"runner store at {root} is fresh" + ("" if aside.moved else " (there was none to set aside)"))
