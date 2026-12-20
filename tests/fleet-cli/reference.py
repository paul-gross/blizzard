"""The Python client the native ones are compared with, without the deprecation notice only it prints."""

import sys

import click

from blizzard.cli.operator_trace import OperatorGroup


def _unmarked(self: OperatorGroup, command: click.Command, path: str) -> None: ...


def silence() -> None:
    """Leave every command unmarked; `tests/unit/cli/test_client_deprecation.py` checks the notice itself."""
    setattr(OperatorGroup, "_deprecate", _unmarked)  # noqa: B010


if __name__ == "__main__":
    silence()
    from blizzard.cli.entry import blizzard

    sys.argv[0] = "blizzard"
    blizzard()
