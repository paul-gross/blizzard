"""The Python client the native ones are compared with, without the deprecation notices only it prints."""

import sys

import click

from winter_fleet.cli.operator_trace import OperatorGroup


def _unmarked(self: OperatorGroup, command: click.Command, path: str) -> None: ...


def _unnoted(self: OperatorGroup, ctx: click.Context, args: list[str]) -> None: ...


def silence() -> None:
    """Leave every command unmarked and unnoted; `tests/unit/cli/test_client_deprecation.py` checks the notices themselves."""
    setattr(OperatorGroup, "_deprecate", _unmarked)  # noqa: B010
    setattr(OperatorGroup, "note_former_name", _unnoted)  # noqa: B010


if __name__ == "__main__":
    silence()
    from winter_fleet.cli.entry import blizzard

    sys.argv[0] = "blizzard"
    blizzard()
