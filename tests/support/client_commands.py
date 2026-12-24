"""Whether a command some text shows exists: walks it through the Rust clients' ``commands.json`` and the Python
command's ``contracts/cli``."""

from __future__ import annotations

import json
import re
import shlex
from typing import Any

from tests.support.repo_files import repo_root

_ROLES = ("hub", "runner")
INVOCATION = re.compile(
    r"(?<![\w/-])(?<!--entrypoint )(blizzard|winter-fleet|winter)[ -](hub|runner)(?![\w./:-])(.*?)(?=(?<![\w/-])(?:blizzard|winter-fleet|winter)[ -](?:hub|runner)(?![\w./:-])|$)"
)
_SHELL_BREAK = re.compile(r"\s(?:\||&&|\|\||;|>|>>|2>|<)\s|\s#|\$\(|\)")
_ALWAYS_ACCEPTED = {"--help", "-h", "--version"}
_QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"")
_TOPICS = repo_root() / "projects" / "fleet-cli-core" / "context" / "topics"


def _tokens(invocation: str, inline: bool) -> list[str]:
    if inline:
        invocation = invocation.replace("\\|", " ")
    invocation = _SHELL_BREAK.split(f" {invocation} ", maxsplit=1)[0]
    cleaned = re.sub(r"[\[\](){}|]", " ", _QUOTED.sub("<text>", invocation))
    return cleaned.split()


def _children(node: dict[str, Any]) -> dict[str, dict[str, Any]]:
    by_name: dict[str, dict[str, Any]] = {}
    for name, child in node.get("commands", {}).items():
        by_name[name] = child
        for alias in child.get("aliases", []):
            by_name[alias] = child
    return by_name


def _declared_options(node: dict[str, Any]) -> set[str]:
    return {
        opt
        for param in node.get("params", [])
        if param["kind"] == "option"
        for opt in [*param["opts"], *param["secondary_opts"]]
    }


#: Options that choose where a command acts or how it answers, never what an edit changes.
_NOT_A_FIELD = {"--tenant", "--hub-url", "--json", "--if-match", "--dir", "--runner", "--runner-url"}


def incomplete(command: str, trees: dict[tuple[str, str], dict[str, Any]]) -> list[str]:
    """What keeps one whole ``winter`` command from running as given: too few or too many operands, an option missing
    its value, or an edit that changes nothing. A ``<placeholder>`` counts as the operand it stands for."""
    program, role, *tokens = shlex.split(command)
    node, path = trees[program, role], [program, role]
    while tokens and (child := _children(node).get(tokens[0])) is not None:
        node = child
        path.append(tokens.pop(0))
    takes_value = {
        opt: not param["flag"] for param in node.get("params", []) for opt in [*param["opts"], *param["secondary_opts"]]
    }
    operands, options = 0, set[str]()
    while tokens:
        token = tokens.pop(0)
        if not token.startswith("-"):
            operands += 1
            continue
        options.add(token)
        if takes_value.get(token, False) and (not tokens or tokens.pop(0).startswith("--")):
            return [f"`{' '.join(path)}` gives {token} no value"]
    least, most = node.get("operands", (0, 0))
    offenders: list[str] = []
    if operands < least or (most is not None and operands > most):
        offenders.append(f"`{' '.join(path)}` has {operands} operands, not {least}")
    if (path[-1] == "edit" or path[2:] == ["chunk", "set"]) and not options - _NOT_A_FIELD:
        offenders.append(f"`{' '.join(path)}` names no field to change")
    return offenders


def invocation_offenders(snippet: str, inline: bool, trees: dict[tuple[str, str], dict[str, Any]]) -> list[str]:
    offenders: list[str] = []
    for match in INVOCATION.finditer(snippet):
        program, role, rest = match.groups()
        node = trees[program, role]
        path = [program, role]
        walking = True
        for token in _tokens(rest, inline):
            if walking and token.startswith(("<", "…")):
                if node.get("commands"):
                    # A placeholder where a command goes names a family; the walk can go no further.
                    break
                walking = False
                continue
            if walking and not token.startswith("-"):
                child = _children(node).get(token)
                if child is not None:
                    node = child
                    path.append(token)
                    continue
                if node.get("commands"):
                    offenders.append(f"`{' '.join(path)}` has no command {token!r}")
                    break
                walking = False
                if node.get("topics") and not (_TOPICS / f"{token}.md").is_file():
                    offenders.append(f"`{' '.join(path)}` has no topic {token!r}")
            if token.startswith("-") and not set(token) <= {"-"}:
                option = token.split("=", 1)[0]
                if option not in _ALWAYS_ACCEPTED and option not in _declared_options(node):
                    offenders.append(f"`{' '.join(path)}` declares no option {option!r}")
        if program == "blizzard" and (current := _current_program(role, path[2:], trees)) is not None:
            offenders.append(f"`{' '.join(path)}` is deprecated; show `{current} {' '.join(path[1:])}`")
    return offenders


def _current_program(role: str, words: list[str], trees: dict[tuple[str, str], dict[str, Any]]) -> str | None:
    """The program that has this old command, or family, under its current name: the Rust client first."""
    for program in ("winter", "winter-fleet"):
        node: dict[str, Any] | None = trees[program, role]
        for word in words:
            node = _children(node).get(word) if node is not None else None
        if words and node is not None:
            return program
    return None


def _client_tree(role: str) -> dict[str, Any]:
    """The commands of the Rust client's ``commands.json``, shaped like a ``contracts/cli`` tree."""
    commands = json.loads((repo_root() / "projects" / f"{role}-cli" / "commands.json").read_text())["commands"]
    # Each client also carries `context`, whose argument names an embedded topic, and `help`, which names commands.
    help_command: dict[str, Any] = {"aliases": [], "params": [], "operands": (0, None)}
    root: dict[str, Any] = {"commands": {"context": {"topics": True}, "help": help_command}}
    for path, spec in commands.items():
        *groups, leaf = path.split()
        node = root
        for group in groups:
            node = node["commands"].setdefault(group, {"commands": {}})
        node["commands"][leaf] = {
            "aliases": spec.get("aliases", []),
            "params": [
                {
                    "kind": "option",
                    "opts": [f"--{p['key']}", *p.get("aliases", [])],
                    "secondary_opts": p.get("secondary", []),
                    "flag": bool(p.get("flag")),
                }
                for p in spec["params"]
                if not p.get("argument")
            ],
            "operands": _operands([p for p in spec["params"] if p.get("argument")]),
        }
    return root


def _operands(arguments: list[dict[str, Any]]) -> tuple[int, int | None]:
    """The fewest and most operands a command takes; no most when one repeats."""
    least = sum(1 for a in arguments if a.get("required"))
    return least, None if any(a.get("nargs") for a in arguments) else len(arguments)


def command_trees() -> dict[tuple[str, str], dict[str, Any]]:
    contracts = repo_root() / "contracts" / "cli"
    services = json.loads((contracts / "winter-fleet.json").read_text())
    return {
        **{("blizzard", role): json.loads((contracts / f"{role}.json").read_text()) for role in _ROLES},
        **{("winter-fleet", role): services["commands"][role] for role in _ROLES},
        **{("winter", role): _client_tree(role) for role in _ROLES},
    }
