"""Compare the complete Python registration tree with the checked-in grammar and ownership ledger."""

import hashlib
import json
import subprocess
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import click

from winter_fleet.cli.get_group import GET_ALIASES
from winter_fleet.cli.main import blizzard

HERE = Path(__file__).parent
# Client-local Rust commands: in root help with no Click counterpart; tests/fleet-cli/context.py checks `context`.
LOCAL = {"help", "context"}
# Direct peer coverage in work_commands.host_order; no Python registration.
NATIVE_ONLY: dict[str, set[str]] = {"hub": {"runner-host move"}, "runner": set()}
ROOT = HERE.parents[1]
# Hub commands that call a project's route. Without --project the native client reads the tenant's projects first,
# where the Python one calls the same path without its project.
PROJECT_LOOKUP = {
    "garden-proposal create",
    "routine create",
    "scope create",
    "scope edit",
    "scope enable",
    "scope get",
    "scope retire",
}


def grammar(command: click.Command) -> str:
    def describe(p: click.Parameter) -> dict[str, Any]:
        fields = p.to_info_dict()
        fields.pop("help", None)
        fields["callback"] = getattr(p.callback, "__qualname__", None)
        fields["range"] = [getattr(p.type, k, None) for k in ("min", "max", "min_open", "max_open")]
        return fields

    data = json.dumps(
        [describe(p) for p in command.params],
        sort_keys=True,
        default=lambda o: getattr(o, "__qualname__", type(o).__qualname__),
    )
    return hashlib.sha256(data.encode()).hexdigest()


def live(role: str) -> dict[str, tuple[click.Command, list[str]]]:
    def walk(group: click.Group, prefix: str) -> Iterator[tuple[str, tuple[click.Command, list[str]]]]:
        ctx = click.Context(group)
        for key in group.list_commands(ctx):
            cmd = group.get_command(ctx, key)
            assert cmd is not None
            path = (prefix + " " + key).strip()
            if isinstance(cmd, click.Group):
                yield from walk(cmd, path)
            else:
                aliases = [a for a in GET_ALIASES if key == "get" and group.get_command(ctx, a) is cmd]
                yield path, (cmd, aliases)

    group = blizzard.get_command(click.Context(blizzard), role)
    assert isinstance(group, click.Group)
    return dict(walk(group, ""))


def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    assert len(result) == len(pairs), "duplicate registration or owner"
    return result


def ledger(role: str) -> dict[str, Any]:
    return json.loads((HERE / f"{role}.json").read_text(), object_pairs_hook=unique)


def spellings(key: str, row: dict[str, Any]) -> list[str]:
    return [key, *(key.removesuffix("get") + a for a in row["aliases"])]


def probe(role: str, path: str, arg: str, code: int = 0) -> str:
    binary = ROOT / "target/debug" / f"winter-{role}"
    with tempfile.TemporaryDirectory() as home:
        result = subprocess.run(
            [binary, *path.split(), arg],
            env={"HOME": home, "BZ_HUB_URL": "http://127.0.0.1:1", "BZ_RUNNER_URL": "http://127.0.0.1:1"},
            cwd=home,
            input="",
            text=True,
            capture_output=True,
            timeout=5,
        )
    assert result.returncode == code and not (result.stdout if code else result.stderr), result
    return result.stderr if code else result.stdout


def check_no_daemon(role: str) -> None:
    """A bare client prints help, and a request it cannot deliver fails there: neither starts any Fleet executable,
    which a recording shim for each name on ``PATH`` would notice."""
    binary = ROOT / "target/debug" / f"winter-{role}"
    live = "status" if role == "hub" else "start"
    with tempfile.TemporaryDirectory() as home:
        shims = Path(home) / "bin"
        shims.mkdir()
        record = Path(home) / "launched"
        for name in ("winter-fleet", "blizzard", "blizzard-hub", "blizzard-runner", "winter-hubd", "winter-runnerd"):
            shim = shims / name
            shim.write_text(f'#!/bin/sh\necho {name} "$@" >> {record}\n')
            shim.chmod(0o755)
        env = {"HOME": home, "PATH": f"{shims}:/usr/bin:/bin"}
        env |= {"BZ_HUB_URL": "http://127.0.0.1:1", "BZ_RUNNER_URL": "http://127.0.0.1:1"}
        bare = subprocess.run([binary], env=env, cwd=home, input="", text=True, capture_output=True, timeout=5)
        failed = subprocess.run([binary, live], env=env, cwd=home, input="", text=True, capture_output=True, timeout=5)
        assert bare.returncode == 0 and f"\nUsage: winter-{role} " in bare.stdout, bare
        assert failed.returncode == 1 and "could not reach" in failed.stderr, failed
        assert not record.exists(), record.read_text()


def check_leaf(role: str, path: str, cmd: click.Command, meta: dict[str, Any], row: dict[str, Any]) -> None:
    prefix = f"winter-{role} {path}"
    ctx = click.Context(cmd, info_name=prefix, terminal_width=500, max_content_width=500)
    # An option the grammar hides still parses; only its help row is gone.
    hidden = {"--" + p["key"] for p in meta["params"] if p.get("hidden") and not p.get("argument")}
    reference = {
        name: (p.is_flag, p.required, p.multiple, p.nargs, p.secondary_opts)
        for p in cmd.get_params(ctx)
        if isinstance(p, click.Option) and not p.hidden
        for name in p.opts
        if name not in hidden
    }
    options = [p for p in meta["params"] if not p.get("argument") and not p.get("hidden")]
    declared = {
        name: (
            p.get("flag", False),
            p.get("required", False),
            p.get("multiple", False),
            p.get("nargs", 1),
            p.get("secondary", []),
        )
        for p in options
        for name in ["--" + p["key"], *p.get("aliases", [])]
    }
    declared["--help"] = (True, False, False, 1, [])
    primary = ["--" + p["key"] for p in options if not p.get("target")] + ["-h"]
    primary += ["--" + p["key"] for p in options if p.get("target")]
    assert declared == reference, (path, "option drift", declared, reference)
    text = probe(role, path, "--help")
    assert all(len(line) <= 100 for line in text.splitlines()), (path, text)
    parts = text.split("\n\n")
    assert parts[0] == meta.get("summary", parts[0]), (path, text)
    usage = next(p for p in parts if p.startswith("Usage: "))
    assert usage.startswith(f"Usage: {prefix} [OPTIONS]"), (path, usage)
    tables = [p for p in parts if p.startswith(("Options:\n", "Target options:\n"))]
    lines = [line for table in tables for line in table.splitlines()[1:] if line.startswith(("  -h, ", "      --"))]
    labels = [line.split()[0].rstrip(",") for line in lines]
    assert labels == primary, (path, labels, primary)
    if "options" in row:
        assert sorted(label for label in labels if label != "-h") == sorted(row["options"]), path
    for p, line in zip((p for p in options if not p.get("target")), lines, strict=False):
        spellings = [*p.get("aliases", []), *p.get("secondary", [])]
        assert all(s in line.replace(",", " ").split() for s in spellings), (path, line)

    # Exercise Click's parser without calling a command or its parameter callbacks; the native client
    # refuses the same word in the shared form.
    invalid = "--zzzz-fleet-unregistered-zzzz"
    try:
        cmd.make_parser(ctx).parse_args([invalid])
    except click.NoSuchOption:
        pass
    else:
        raise AssertionError(f"{path} unexpectedly accepts {invalid}")
    error = probe(role, path, invalid, 2)
    assert error.startswith(f"error: unknown option '{invalid}'\nUsage: {prefix} [OPTIONS]"), (path, error)
    assert error.endswith(f"\nFor help, run '{prefix} --help'.\n"), (path, error)


def reconcile(role: str, cases: list[str]) -> None:
    check_no_daemon(role)
    group = "chunk" if role == "hub" else "artifact"
    typo = {"hub": ("chnk", "chunk"), "runner": ("artifcat", "artifact")}[role]
    assert probe(role, "", typo[0], 2) == (
        f"error: unknown command '{typo[0]}'\ntip: did you mean '{typo[1]}'?\n"
        f"Usage: winter-{role} [OPTIONS] <COMMAND>\nFor help, run 'winter-{role} --help'.\n"
    )
    assert probe(role, group, "lst", 2).startswith("error: unknown command 'lst'\ntip: did you mean 'list'?\n")
    saved = ledger(role)
    registrations = live(role)
    native = NATIVE_ONLY[role]
    assert {key for key, row in saved.items() if row.get("native_only")} == native
    assert set(registrations) == set(saved) - native, set(registrations) ^ (set(saved) - native)
    catalog = json.loads((ROOT / f"projects/{role}-cli/commands.json").read_text(), object_pairs_hook=unique)[
        "commands"
    ]
    implemented = {k for k, v in saved.items() if v["state"] == "implemented"}
    assert implemented == set(catalog), implemented ^ set(catalog)
    assert len(implemented) == (206 if role == "hub" else 60)
    excluded = {k for k, v in saved.items() if v["state"] == "excluded"}
    assert excluded == set(
        (
            "host|init|migrate|config check|config check-forges|config import-legacy|secret rotate-key"
            if role == "hub"
            else "host|init|migrate|ingest|store reset|transcript backfill|transcript reship|prompt list|prompt get|prompt diff|prompt status|harness status|external-usage probe|opencode attend|opencode compatibility|opencode drive|sentinel-tool"
        ).split("|")
    )
    assert sum(len(v["aliases"]) for v in saved.values() if v["state"] != "excluded") == (50 if role == "hub" else 12)
    groups: dict[str, set[str]] = {}
    foundation = "status" if role == "hub" else "start"
    assert foundation in implemented and len(set(cases)) == len(cases) == (24 if role == "hub" else 26)
    for key, row in saved.items():
        if key not in native:
            cmd, aliases = registrations[key]
            assert (row["grammar"], row["hidden"], row["aliases"]) == (grammar(cmd), cmd.hidden, aliases), key
        assert not row["enabled"], key
        if key in excluded:
            assert not row["owner"]
            for path in spellings(key, row):
                assert probe(role, path, "--help", 2).startswith("error: unknown command "), path
            continue
        assert key in implemented and row["owner"], key
        if key in ("login", "logout"):
            from admin_commands import AdminCommands

            assert callable(getattr(AdminCommands, row["evidence"]["session"])), key
        else:
            assert bool(row["evidence"]["peer"]) == ((role, key) != ("hub", "settings unset")), key
        meta = catalog[key]
        if role == "hub":
            # Click takes body-file and graph mint's path as text to admit stdin.
            paths = (
                {
                    p.name.replace("_", "-")
                    for p in registrations[key][0].params
                    if p.name and isinstance(p.type, (click.Path, click.File))
                }
                if key in registrations
                else set()
            )
            paths.update(p["key"] for p in meta["params"] if p["key"] in {"body-file", "path"})
            marked = {p["key"] for p in meta["params"] if p.get("kind") == "file"}
            assert paths == marked, (key, paths ^ marked)
        assert meta["area"] == row["owner"].replace("-", "_"), key
        assert meta.get("hidden", False) == row["hidden"] and meta.get("aliases", []) == row["aliases"], key
        if key == foundation:
            assert row["owner"] == ("queue" if role == "hub" else "pause")
            assert set(row["branches"]) == set(row["cases"]) == set(cases) and cases, f"{role} {key}: coverage drift"
        parts = key.split()
        for i, name in enumerate(parts):
            children = groups.setdefault(" ".join(parts[:i]), set())
            if not row["hidden"]:
                children.add(name)
        # `help` reads only the command's words, so a trailing valued option or `--` cannot make it run.
        valued = next(("--" + p["key"] for p in meta.get("params", []) if not p.get("argument")), "")
        for path in spellings(key, row):
            if key in native:
                assert probe(role, path, "--help").startswith(meta["summary"] + "\n")
            else:
                check_leaf(role, path, registrations[key][0], meta, row)
            assert probe(role, f"help {path} {valued}", "--") == probe(role, path, "--help"), (role, path)
    for path, children in groups.items():
        shown = probe(role, path, "--help")
        *words, last = ["help", *path.split()]
        assert probe(role, path, "-h") == shown == probe(role, " ".join(words), last), (role, path)
        assert f"\nUsage: winter-{role} {path} [OPTIONS] <COMMAND>\n".replace("  ", " ") in shown, (role, path)
        names = listed(shown)
        expected = children | (LOCAL if path == "" else set[str]())
        assert sorted(names) == sorted(expected), (role, path, names, expected)


def listed(help_text: str) -> list[str]:
    """The names a group's help lists: the first word of each indented line before its options."""
    listing = help_text.split("\nOptions:\n")[0]
    return [line.split()[0] for line in listing.splitlines() if line.startswith("  ")]
