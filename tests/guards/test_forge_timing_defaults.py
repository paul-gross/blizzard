"""The clients that cannot import the hub domain state its forge call-timing defaults and limit; each copy must match."""

import re
from pathlib import Path

import click
import pytest

from winter_fleet.hub.cli import forge as cli
from winter_fleet.hub.domain.config.forges import (
    DEFAULT_ATTEMPT_TIMEOUT_SECONDS,
    DEFAULT_RETRY_DELAYS_SECONDS,
    MAX_RETRY_DELAYS,
)

ROOT = Path(__file__).resolve().parents[2]
BOARD = ROOT / "web/projects/hub/src/app/setup/forges/forge.domain.ts"
NATIVE = ROOT / "projects/hub-cli/src/connections.rs"


def _numbers(path: Path, name: str) -> list[float]:
    """The value declared for constant ``name`` in a TypeScript or Rust source."""
    declared = re.search(rf"\bconst {name}\b[^=]*=\s*\[?([\d., ]+)\]?;", path.read_text(encoding="utf-8"))
    assert declared, f"{path.name} no longer declares {name}"
    return [float(part) for part in declared.group(1).split(",")]


def test_the_board_states_the_hubs_defaults_and_limit() -> None:
    assert _numbers(BOARD, "DEFAULT_ATTEMPT_TIMEOUT_SECONDS") == [DEFAULT_ATTEMPT_TIMEOUT_SECONDS]
    assert _numbers(BOARD, "DEFAULT_RETRY_DELAYS_SECONDS") == list(DEFAULT_RETRY_DELAYS_SECONDS)
    assert _numbers(BOARD, "MAX_RETRY_DELAYS") == [MAX_RETRY_DELAYS]


def test_the_native_cli_states_the_hubs_defaults() -> None:
    assert _numbers(NATIVE, "DEFAULT_ATTEMPT_TIMEOUT") == [DEFAULT_ATTEMPT_TIMEOUT_SECONDS]
    assert _numbers(NATIVE, "DEFAULT_RETRY_DELAYS") == list(DEFAULT_RETRY_DELAYS_SECONDS)


def test_the_python_cli_states_the_hubs_defaults() -> None:
    assert cli.SHOWN_DEFAULT_ATTEMPT_TIMEOUT == DEFAULT_ATTEMPT_TIMEOUT_SECONDS
    assert cli.SHOWN_DEFAULT_RETRY_DELAYS == DEFAULT_RETRY_DELAYS_SECONDS


@pytest.mark.parametrize("verb", ["create", "edit"])
def test_the_python_cli_help_names_the_hubs_defaults(verb: str) -> None:
    command = cli.forge_group.commands[verb]
    helps = {p.name: p.help for p in command.params if isinstance(p, click.Option)}
    delays = ",".join(f"{d:g}" for d in DEFAULT_RETRY_DELAYS_SECONDS)

    assert f"the hub's, {DEFAULT_ATTEMPT_TIMEOUT_SECONDS:g})" in (helps["attempt_timeout"] or "")
    assert f"the hub's, {delays})" in (helps["retry_delays"] or "")
