"""The host as its records state it, refused in a CLI verb's words when they resolve to no valid host."""

from __future__ import annotations

import click

from winter_fleet.runner.host_config import HostConfig
from winter_fleet.runner.host_record_seed import HostRecordReads


def recorded_host_of(reads: HostRecordReads) -> HostConfig:
    """The host with its workspaces and subscriptions the active records ``reads`` holds; records that resolve to no
    valid host refuse the verb."""
    try:
        return reads.recorded_host_config()
    except ValueError as exc:
        raise click.ClickException(f"host: {exc}") from exc
