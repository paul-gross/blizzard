"""A live-client command names its native replacement on stderr and is otherwise unchanged, a local one run under an old
program name names `winter-fleet`, and `winter-fleet` has only the local and stopped-host commands (unit tier)."""

from __future__ import annotations

import click
import pytest
from click.testing import CliRunner

from winter_fleet.cli.operator_trace import OperatorGroup, running_host_command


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
@click.pass_context
def tick(ctx: click.Context) -> None:
    click.echo(f"ticked; instead of {running_host_command(ctx)}" if running_host_command(ctx) else "ticked")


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
        (
            ["tick"],
            "ticked\n",
            0,
            "`winter hub tick` while the host runs, and `winter-fleet hub tick` while it is stopped",
        ),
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


@pytest.mark.parametrize("program", ["blizzard", "blizzard-hub", "blizzard-runner"])
@pytest.mark.parametrize("argv", [["host"], ["secret", "rotate"]])
def test_a_local_command_under_an_old_program_name_prints_one_notice(program: str, argv: list[str]) -> None:
    result = CliRunner().invoke(root, argv, prog_name=program)
    path = " ".join(argv)
    assert result.stderr == f"`{program} {path}` is deprecated. Use `winter-fleet hub {path}`.\n"
    assert (result.stdout, result.exit_code) == (CliRunner().invoke(root, argv).stdout, 0)


@pytest.mark.parametrize("argv", [["status"], ["tick"], ["secret", "get"]])
def test_a_live_command_under_an_old_program_name_prints_only_its_own_notice(argv: list[str]) -> None:
    assert CliRunner().invoke(root, argv, prog_name="blizzard").stderr.count("\n") == 1


_SERVICES = root.services("Run the hub.")


@pytest.mark.parametrize(
    ("argv", "stdout"),
    [
        (["host"], "hosting\n"),
        (["secret", "rotate"], "rotated\n"),
        (["tick"], "ticked; instead of winter hub tick\n"),
    ],
)
def test_winter_fleet_runs_a_local_or_stopped_command_with_no_notice(argv: list[str], stdout: str) -> None:
    CliRunner().invoke(root, argv)  # the old root marks the same commands; the copies stay unmarked
    result = CliRunner().invoke(_SERVICES, argv, prog_name="winter-fleet hub")
    assert (result.stdout, result.stderr, result.exit_code) == (stdout, "", 0)


@pytest.mark.parametrize(
    ("argv", "path", "replacement"),
    [
        (["status"], "status", "winter hub status"),
        (["st"], "st", "winter hub status"),
        (["status", "--json"], "status", "winter hub status"),
        (["secret", "get", "x"], "secret get", "winter hub secret get"),
    ],
)
def test_winter_fleet_refuses_a_live_command_by_naming_its_replacement(
    argv: list[str], path: str, replacement: str
) -> None:
    result = CliRunner().invoke(_SERVICES, argv, prog_name="winter-fleet hub")
    assert (result.stdout, result.exit_code) == ("", 2)
    assert f"`winter-fleet hub {path}` is not a command" in result.stderr
    assert f"Use `{replacement}`." in result.stderr


def test_winter_fleet_help_lists_only_what_it_has() -> None:
    ctx = click.Context(_SERVICES)
    assert _SERVICES.list_commands(ctx) == ["host", "secret", "tick"]
    assert root.list_commands(click.Context(root)) == ["host", "secret", "st", "status", "tick"]
