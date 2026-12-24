"""Every operation the old commands carried has an owner (unit tier, blizzard:cli-contract).

Each leaf of ``blizzard hub`` and ``blizzard runner``, under each of its spellings, is owned in each host state — the
daemon running or stopped — by exactly one of: a ``winter-fleet`` service invocation, a ``winter`` live client command
in ``projects/<role>-cli/commands.json``, or a refusal the operator is told. The hidden ``dev`` root and every
subprocess a deployment or the runner itself spawns are owned the same way. An operation with no owner fails here."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import click
import pytest
from click.testing import CliRunner

from tests.support.repo_files import repo_root
from winter_fleet.cli.get_group import GET_ALIASES
from winter_fleet.cli.main import blizzard, services
from winter_fleet.cli.operator_trace import named_command
from winter_fleet.runner.cli import STOPPED_HOST_COMMANDS

_ROOT = repo_root()
_ROLES = ("hub", "runner")
#: Old spellings each role's deprecation notice points past.
_RENAMED = {"hub": {"chunk pm": "chunk work-items"}, "runner": {"attach": "artifact create", "pm-items": "work-items"}}

type State = Literal["running", "stopped"]


@dataclass(frozen=True)
class Owner:
    """Who carries one operation: ``service`` (``winter-fleet``), ``client`` (``winter``) or ``refusal``."""

    kind: Literal["service", "client", "refusal"]
    argv: str


#: Modes of a carried command that its split does not cover: each maps to its own owner per state.
_FLAG_MODES: dict[tuple[str, str, str], dict[State, Owner]] = {
    ("runner", "tick", "--host"): {
        "running": Owner("client", "winter runner tick --host"),
        "stopped": Owner("refusal", "no host is serving"),
    },
}

#: The hidden developer root, carried whole by ``winter-fleet dev``: each leaf and the modes it keeps.
_DEV = {
    "check-invariants": {
        "stopped stores": ("--runner-dir", "--hub-dir", "--allow-external-db"),
        "live endpoints": ("--hub-url", "--dir", "--runner-url"),
    },
}

#: Subprocesses that run a Fleet executable, outside the ``winter-fleet`` spellings the scan below resolves: each
#: with why it may name what it names.
_SPAWNED_ELSEWHERE = {
    "src/winter_fleet/tools/store_fold/history.py": "runs the previous release's own executables, which predate "
    "winter-fleet, to build the store that release left",
}


def _leaves(group: click.Group, prefix: str = "") -> dict[str, list[str]]:
    """Every leaf under ``group`` with each spelling it answers to."""
    ctx = click.Context(group)
    found: dict[str, list[str]] = {}
    for name in group.list_commands(ctx):
        command = group.get_command(ctx, name)
        assert command is not None
        path = f"{prefix} {name}".strip()
        if isinstance(command, click.Group):
            found |= _leaves(command, path)
        else:
            aliases = [a for a in GET_ALIASES if name == "get" and group.get_command(ctx, a) is command]
            found[path] = [path, *(path.removesuffix("get") + alias for alias in aliases)]
    return found


def _root(group: click.Group, role: str) -> click.Group:
    command = group.get_command(click.Context(group), role)
    assert isinstance(command, click.Group)
    return command


def _catalog(role: str) -> dict[str, Any]:
    return json.loads((_ROOT / f"projects/{role}-cli/commands.json").read_text())["commands"]


def _owner(role: str, path: str, carried: set[str], state: State) -> Owner:
    renamed = _RENAMED[role].get(path, path)
    stopped = STOPPED_HOST_COMMANDS if role == "runner" else frozenset[str]()
    if path in carried and path not in stopped:
        return Owner("service", f"winter-fleet {role} {path}")
    if state == "running":
        return Owner("client", f"winter {role} {renamed}")
    if path in stopped:
        return Owner("service", f"winter-fleet {role} {path}")
    return Owner("refusal", f"winter {role} {renamed}")


@pytest.mark.parametrize("role", _ROLES)
def test_every_spelling_has_an_owner_while_the_host_runs_and_while_it_is_stopped(role: str) -> None:
    old = _leaves(_root(blizzard, role))
    carried = set(_leaves(_root(services, role)))
    catalog = _catalog(role)
    unowned: list[str] = []
    for path, spellings in old.items():
        for spelling in spellings:
            alias = spelling.rsplit(" ", 1)[-1] if spelling != path else None
            for state in ("running", "stopped"):
                owner = _owner(role, path, carried, state)
                if owner.kind == "client":
                    key = owner.argv.removeprefix(f"winter {role} ")
                    entry = catalog.get(key)
                    if entry is None or (alias is not None and alias not in entry.get("aliases", [])):
                        unowned.append(f"{spelling} ({state}): `{owner.argv}` is not in the {role} client")
                elif owner.kind == "service" and path not in carried:
                    unowned.append(f"{spelling} ({state}): `{owner.argv}` is not carried")
    assert not unowned, "\n".join(unowned)


@pytest.mark.parametrize("role", _ROLES)
def test_a_live_only_command_under_winter_fleet_is_refused_naming_its_client(role: str) -> None:
    """The stopped-state refusal is the one ``winter-fleet`` gives, before any host is reached."""
    old = _leaves(_root(blizzard, role))
    carried = set(_leaves(_root(services, role)))
    refused = {path: _owner(role, path, carried, "stopped") for path in old}
    refused = {path: owner for path, owner in refused.items() if owner.kind == "refusal"}
    assert refused
    for path, owner in refused.items():
        result = CliRunner().invoke(services, [role, *path.split()])
        assert result.exit_code == 2 and f"Use `{owner.argv}`" in result.output, (path, result.output)


@pytest.mark.parametrize("role", _ROLES)
def test_every_carried_command_is_an_old_one_or_a_new_local_one(role: str) -> None:
    """``winter-fleet`` adds no command the inventory above cannot see, other than one ``winter`` lacks entirely."""
    old = set(_leaves(_root(blizzard, role)))
    carried = set(_leaves(_root(services, role)))
    assert carried <= old
    assert not carried & set(_catalog(role)) - (STOPPED_HOST_COMMANDS if role == "runner" else set())


def test_every_flag_mode_names_a_client_option_and_its_stopped_refusal(tmp_path: Path) -> None:
    for (role, path, flag), owners in _FLAG_MODES.items():
        params = {"--" + p["key"] for p in _catalog(role)[path]["params"]}
        assert owners["running"].argv == f"winter {role} {path} {flag}" and flag in params
        result = CliRunner().invoke(services, [role, *path.split(), flag, "--dir", str(tmp_path)])
        assert result.exit_code == 1 and owners["stopped"].argv in result.output, result.output


def test_the_dev_root_is_carried_whole_and_hidden() -> None:
    carried = _root(services, "dev")
    assert carried is _root(blizzard, "dev") and carried.hidden
    leaves = _leaves(carried)
    assert set(leaves) == set(_DEV), set(leaves) ^ set(_DEV)
    for path, modes in _DEV.items():
        command = carried.get_command(click.Context(carried), path)
        assert command is not None
        options = {opt for param in command.params for opt in param.opts}
        for flags in modes.values():
            assert set(flags) <= options, (path, set(flags) - options)


_INVOCATION = re.compile(r"(?<![\w./-])(?:\S*/)?winter-fleet((?: [a-z][a-z-]*)+)")
#: A former executable as the program of a spawn: ``run("blizzard-hub", …)`` or ``["blizzard", …]``.
_FORMER = re.compile(r"""(?:\brun\(|\[)\s*["'](?:blizzard|blizzard-hub|blizzard-runner)["'],""")


def _deployment_files() -> list[Path]:
    packaging = [p for p in (_ROOT / "packaging").rglob("*") if p.is_file() and p.suffix in ("", ".sh", ".service")]
    return [*packaging, _ROOT / "packaging/docker/Dockerfile"]


def test_every_deployment_invocation_is_a_carried_command() -> None:
    """The container entry point and the systemd units run only what ``winter-fleet`` carries."""
    found: list[str] = []
    for path in _deployment_files():
        for line in path.read_text().splitlines():
            if line.lstrip().startswith("#"):
                continue
            for match in _INVOCATION.finditer(line):
                found.append(match.group(1).strip())
    assert found
    for words in found:
        names, _ = named_command(services, click.Context(services), words.split())
        assert names and names[-1] == words.split()[len(names) - 1], words
        assert len(names) >= 2, f"`winter-fleet {words}` names no carried command"


def test_the_runner_spawns_its_harness_driver_through_a_carried_command() -> None:
    from winter_fleet.runner.harness.opencode_v2 import adapter

    for verb in ("drive", "attend"):
        argv = adapter._driver_argv(("winter-fleet",), verb)  # pyright: ignore[reportPrivateUsage]
        names, command = named_command(services, click.Context(services), argv[1:])
        assert names == argv[1:] and not isinstance(command, click.Group), argv


def test_only_the_declared_sites_spawn_a_former_executable() -> None:
    spawning = {
        str(path.relative_to(_ROOT)) for path in (_ROOT / "src").rglob("*.py") if _FORMER.search(path.read_text())
    }
    assert spawning == set(_SPAWNED_ELSEWHERE), spawning ^ set(_SPAWNED_ELSEWHERE)
