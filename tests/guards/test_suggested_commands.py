"""Every client command the product itself suggests exists (unit tier, blizzard:docs-references).

The operator docs have their own guard; this one reads the commands written in source: the services' messages and
prompts, each f-string's values standing as placeholders, and what the two web apps show. The Python CLIs the Rust
clients replace are not read. Each is walked through the Rust clients' ``commands.json``, so a message
naming a command or option the client does not have goes red here. The whole commands a reader pastes are read as they are
rendered, the board's from the specs that pin them, and must also hold every operand and value they need."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from tests.support.client_commands import command_trees, incomplete, invocation_offenders
from tests.support.repo_files import repo_root
from winter_fleet.runner.lifecycle.takeover import TakeoverCommand

_SERVICES = repo_root() / "src" / "winter_fleet"
_WEB = repo_root() / "web" / "projects"

#: A command as a message quotes it: up to the quote, backtick, tag or line that ends it.
_QUOTED_COMMAND = re.compile(
    r"(?:winter-fleet|winter|blizzard) (?:hub|runner) (?!event stream)[a-z](?:<[\w |-]+>|[^`\"'\n<;,.()])*"
)
#: A comment in a web source, which no reader sees.
_WEB_COMMENT = re.compile(r"/\*.*?\*/|<!--.*?-->|^\s*//[^\n]*", re.DOTALL | re.MULTILINE)
#: A value a TypeScript template or an Angular binding fills in.
_WEB_VALUE = re.compile(r"\$\{[^}]*\}|\{\{[^}]*\}\}")
#: The replaced CLIs' own copy, but for the two modules the service commands `init`, `add` and `retire` stand in.
_REPLACED_CLIS = (_SERVICES / "hub" / "cli", _SERVICES / "runner" / "cli")
_STANDING = {_SERVICES / "runner" / "cli" / "runtime.py", _SERVICES / "runner" / "cli" / "runners.py"}
#: A command the board builds, `hubCommand(label, [word, …], …)`, and the paths its Setup table holds.
_BUILT_COMMAND = re.compile(r"hubCommand\(\s*(?:'[^']*'|`[^`]*`),\s*\[(?P<words>.*?)\]\s*,\s*\w", re.DOTALL)
_SETUP_PATH = re.compile(r"^  \w+: \[(?P<words>'[^\]]+')\],$", re.MULTILINE)
_WORD = re.compile(r"'([^']*)'")


#: The board specs whose expectations are whole rendered commands.
_RENDERED = (
    "hub/src/app/core/hub-command.model.spec.ts",
    "hub/src/app/setup/config-cli.model.spec.ts",
    "hub/src/app/setup/urgencies/urgencies.model.spec.ts",
    "hub/src/app/setup/urgencies/urgency-detail.model.spec.ts",
)
_RENDERED_COMMAND = re.compile(r"['`](winter hub [^'`\n]+)['`]")


def _sources() -> list[Path]:
    services = [
        p
        for suffix in ("*.py", "*.md")
        for p in _SERVICES.rglob(suffix)
        if "migrations" not in p.parts
        and p.name != "README.md"
        and (p in _STANDING or not any(p.is_relative_to(cli) for cli in _REPLACED_CLIS))
    ]
    web = [p for suffix in ("*.ts", "*.html") for p in _WEB.rglob(suffix) if not _is_test(p)]
    return sorted([*services, *web])


def _is_test(path: Path) -> bool:
    return path.name.endswith((".spec.ts", ".stories.ts", ".builders.ts")) or "testing" in path.parts


def _messages(source: str) -> list[str]:
    """Every string a module holds but its docstrings, an f-string whole with ``<value>`` for each value."""
    nodes = list(ast.walk(ast.parse(source)))
    skipped = {id(node.value) for node in nodes if isinstance(node, ast.Expr)}
    skipped |= {id(part) for node in nodes if isinstance(node, ast.JoinedStr) for part in node.values}
    found: list[str] = []
    for node in nodes:
        if id(node) in skipped:
            continue
        if isinstance(node, ast.JoinedStr):
            found.append("".join(str(p.value) if isinstance(p, ast.Constant) else "<value>" for p in node.values))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            found.append(node.value)
    return found


def _suggested(path: Path) -> list[str]:
    text = path.read_text()
    shown = _messages(text) if path.suffix == ".py" else [_WEB_VALUE.sub("<value>", _WEB_COMMENT.sub("", text))]
    found = [match.group(0) for message in shown for match in _QUOTED_COMMAND.finditer(message)]
    if path.suffix == ".ts":
        for match in _BUILT_COMMAND.finditer(text):
            found.append(" ".join(["winter hub", *_WORD.findall(match["words"])]))
    if path.name == "config-cli.model.ts":
        found += [" ".join(["winter hub", *_WORD.findall(m["words"])]) for m in _SETUP_PATH.finditer(text)]
    return found


def test_every_suggested_command_exists() -> None:
    trees = command_trees()
    offenders = [
        f"{path.relative_to(repo_root())}: {offender}"
        for path in _sources()
        for command in _suggested(path)
        for offender in invocation_offenders(command, False, trees)
    ]
    assert not offenders, "\n".join(offenders)


def _rendered(path: str) -> list[str]:
    found = _RENDERED_COMMAND.findall((_WEB / path).read_text())
    return [command.replace("${AT}", "--tenant ten_a --hub-url https://hub.example.invalid") for command in found]


@pytest.mark.parametrize("spec", _RENDERED)
def test_every_rendered_board_command_is_whole(spec: str) -> None:
    trees = command_trees()
    commands = _rendered(spec)
    assert commands, "no rendered command found; the spec moved or changed shape"
    for command in commands:
        assert "--hub-url" in command, command
        assert not invocation_offenders(command, False, trees) + incomplete(command, trees), command


def test_the_composed_takeover_command_is_whole() -> None:
    trees = command_trees()
    command = TakeoverCommand("ch_1", "/srv/a host", "rn_1").wrapped
    assert not invocation_offenders(command, False, trees) + incomplete(command, trees)


@pytest.mark.parametrize(
    "command",
    [
        "winter hub chunk get",
        "winter hub chunk get ch_1 extra",
        "winter hub settings set default_urgency",
        "winter runner takeover",
        "winter hub repo edit api --tenant ten_a",
        "winter hub repo edit api --name --tenant ten_a",
        "winter hub chunk set ch_1",
    ],
)
def test_a_command_missing_what_it_needs_is_an_offender(command: str) -> None:
    assert incomplete(command, command_trees())


@pytest.mark.parametrize(
    "line",
    [
        'f"run `winter hub credential check {c.name} --repo {r} --bogus x`"',
        '"run `winter hub graph enable <graph_id> "\n    "--bogus x`"',
        'f"run `blizzard hub chunk requeue {chunk}`"',
    ],
)
def test_a_bad_command_in_a_message_is_found_and_refused(line: str, tmp_path: Path) -> None:
    module = tmp_path / "message.py"
    module.write_text(f"MESSAGE = ({line})\n")
    trees = command_trees()
    assert [offender for command in _suggested(module) for offender in invocation_offenders(command, False, trees)]


def test_an_unknown_option_after_a_placeholder_is_an_offender() -> None:
    assert invocation_offenders("winter hub urgency create <slug> --bogus", False, command_trees())


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("src/winter_fleet/hub/delivery/actions/forge_auth.py", "winter hub credential check <value> --repo <value>"),
        ("src/winter_fleet/runner/cli/runtime.py", "winter hub runner reinstate <value>"),
        ("src/winter_fleet/runner/lifecycle/takeover.py", "winter runner takeover"),
        ("web/projects/hub/src/app/setup/config-cli.model.ts", "winter hub secret set"),
        ("web/projects/hub/src/app/setup/urgencies/urgencies.model.ts", "winter hub urgency position --first"),
        ("web/projects/hub/src/app/board/inspect-command.ts", "winter hub chunk get"),
        ("web/projects/hub/src/app/runners/runner-rows.model.ts", "winter runner start --runner"),
    ],
)
def test_the_scan_reads_each_kind_of_source(source: str, expected: str) -> None:
    """A moved or rewritten source would otherwise reduce this guard to a green no-op."""
    assert any(command.startswith(expected) for command in _suggested(repo_root() / source))
