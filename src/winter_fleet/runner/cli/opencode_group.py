"""Lazy OpenCode command selection."""

import click

from winter_fleet.cli.lazy_group import LazyGroup


@click.group(
    "opencode",
    cls=LazyGroup,
    lazy={
        "drive": "winter_fleet.runner.cli.opencode_drive:opencode_drive",
        "attend": "winter_fleet.runner.cli.opencode_attend:opencode_attend",
        "compatibility": "winter_fleet.runner.cli.opencode:opencode_compatibility",
    },
)
def opencode_group() -> None:
    """OpenCode's admitted-version compatibility diagnostics, for either major version, the OpenCode 2 turn driver, and
    OpenCode 2 takeover."""
