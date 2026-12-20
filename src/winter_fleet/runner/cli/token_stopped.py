"""``runner token set`` on a stopped host: the runner's hub token sealed in the store through the host command root,
under the store write guard."""

from __future__ import annotations

import os
from typing import cast

import click

from winter_fleet.cli.collaborators import CliCollaborators
from winter_fleet.cli.runtime import click_exception_on
from winter_fleet.foundation.secrets.value import SecretValueBlank
from winter_fleet.runner.cli.daemon import Door
from winter_fleet.runner.cli.directory import load_host
from winter_fleet.runner.cli.host_command_root import host_command_root
from winter_fleet.runner.cli.store_guard import resolve_runner, store_write_guard
from winter_fleet.runner.config_table import ConfigError
from winter_fleet.runner.host_keys import key_source
from winter_fleet.runner.hosting.roster import IReadHostRoster
from winter_fleet.runner.hub.sealed_tokens import HubTokens


def set_on_stopped_host(ctx: click.Context, directory: str, door: Door, runner: str | None, value: str) -> None:
    """Seal ``value`` as the selected runner's next token in the stopped host's store, refused before sealing when
    the host's key does not resolve."""
    config = load_host(directory)
    with host_command_root(
        config,
        clock=CliCollaborators.of(ctx).wall_clock,
        environ=os.environ,
        collaborators={"roster": IReadHostRoster, "tokens": HubTokens},
    ) as opened:
        roster = cast(IReadHostRoster, opened["roster"])
        with click_exception_on(ConfigError):
            entry = resolve_runner(config, runner, roster)
        if entry.id is None:
            raise click.ClickException(
                f"runner {entry.name} has no id in {config.config_path}, so it holds no hub token to set"
            )
        with store_write_guard(
            config, action=f"set runner {entry.name}'s hub token", door=door, roster=roster, refuse_foreign=True
        ):
            with click_exception_on(ConfigError):
                tokens = cast(HubTokens, opened["tokens"]).ready_to_seal()
            with click_exception_on(SecretValueBlank):
                revision = tokens.replace(entry.id, value, verdict=None)
    click.echo(
        f"runner {entry.name} ({entry.id}): hub token set in the host store at revision {revision}, sealed under "
        f"{key_source(os.environ, config.layout)}; it takes effect at the host's next start, which must resolve the "
        "same key"
    )
