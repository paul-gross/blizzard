"""A live-client command names its native replacement on stderr and is otherwise unchanged (unit tier)."""

from __future__ import annotations

import click
import pytest
from click.testing import CliRunner

from blizzard.cli.operator_trace import OperatorGroup


@click.group(
    cls=OperatorGroup,
    lazy={},
    trace_root="hub",
    local=frozenset({"host", "secret rotate"}),
    renamed={"st": "status"},
    stopped=frozenset({"tick"}),
)
def root() -> None: ...


@root.command("status")
def status() -> None:
    click.echo("data")
    raise SystemExit(3)


@root.command("st")
def old_status() -> None:
    click.echo("data")


@root.command("tick")
def tick() -> None:
    click.echo("ticked")


@root.command("host")
def host() -> None:
    click.echo("hosting")


@root.group("secret")
def secret() -> None: ...


@secret.command("get")
def secret_get() -> None:
    click.echo("secret")


@secret.command("rotate")
def secret_rotate() -> None:
    click.echo("rotated")


@pytest.mark.parametrize(
    ("argv", "stdout", "code", "replacement"),
    [
        (["status"], "data\n", 3, "`winter hub status`"),
        (["st"], "data\n", 0, "`winter hub status`"),
        (["tick"], "ticked\n", 0, "`winter hub tick` while the hub host runs"),
        (["secret", "get"], "secret\n", 0, "`winter hub secret get`"),
        (["host"], "hosting\n", 0, None),
        (["secret", "rotate"], "rotated\n", 0, None),
    ],
)
def test_only_a_live_client_command_names_its_replacement(
    argv: list[str], stdout: str, code: int, replacement: str | None
) -> None:
    result = CliRunner().invoke(root, argv)
    assert (result.stdout, result.exit_code) == (stdout, code)
    notice = f"DeprecationWarning: The command {argv[-1]!r} is deprecated. Use {replacement}.\n"
    assert result.stderr == (notice if replacement else "")
