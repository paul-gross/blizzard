"""``runner prompt clear`` and ``install`` on a stopped host: the workspaces its records hold once its file's tables
are seeded, read through the host command root over its store."""

from __future__ import annotations

import os
from typing import cast

import click

from winter_fleet.cli.collaborators import CliCollaborators
from winter_fleet.runner.cli.host_command_root import host_command_root
from winter_fleet.runner.host_config import HostConfig
from winter_fleet.runner.host_record_seed import HostRecordReads
from winter_fleet.runner.host_records.model import HostRecord
from winter_fleet.runner.store.errors import RunnerStoreError


def held_workspaces(ctx: click.Context, host: HostConfig) -> tuple[HostRecord, ...]:
    """The stopped host's active workspace records as they stand once its file's tables are seeded, read with no
    write."""
    try:
        with host_command_root(
            host,
            clock=CliCollaborators.of(ctx).wall_clock,
            environ=os.environ,
            collaborators={"reads": HostRecordReads},
        ) as opened:
            return cast(HostRecordReads, opened["reads"]).seeded().workspaces
    except RunnerStoreError as exc:
        raise click.ClickException(f"could not read the runner store at {host.db_url}: {exc}") from exc
