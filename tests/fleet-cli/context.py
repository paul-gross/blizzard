"""Read the usage guide packaged in each Rust client against its authored Markdown, offline and without side effects.

`slice ROLE...` runs the built clients with every service, tracing and worker surface pointed at a peer that must stay
silent. `full` packages one role at a time, reads every advertised topic directly and through the launcher from outside
the checkout, then proves a source edit reaches the rebuilt clients.
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import tomllib
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, ClassVar

import yaml

ROOT = Path(__file__).resolve().parents[2]
TOPICS = ROOT / "projects/fleet-cli-core/context/topics"
LAUNCHER = ROOT / "target/fleet/launcher/debug/winter"
VERSION = tomllib.loads((ROOT / "Cargo.toml").read_text())["workspace"]["package"]["version"]
HEADER = re.compile(r"<!-- source: builtin; cli_version: (\S+); topic: (\S+) -->\n\n")
INVALID = [
    "Index",
    "/index",
    "index/",
    "index.md",
    "work/../index",
    "..",
    "%2e%2e/index",
    "/etc/passwd",
    "a//b",
    "x-",
    "wörk",
]
# Factory names a context address must never resolve through another scope.
UNKNOWN = ["nope", "work/inspect", "artifact", "spec", "plan", "prompt", "artifact/spec", "graph"]


Topics = dict[str, tuple[dict[str, Any], str]]


def sources() -> Topics:
    found: Topics = {}
    for file in sorted(TOPICS.rglob("*.md")):
        text = file.read_text()
        assert text.startswith("---\n"), file
        meta, body = text[4:].split("\n---\n", 1)
        found[file.relative_to(TOPICS).with_suffix("").as_posix()] = (yaml.safe_load(meta), body)
    return found


def aliases(topics: dict[str, Any]) -> dict[str, str]:
    return {p.removesuffix("/index"): p for p in topics if p.endswith("/index")}


class Peer(BaseHTTPRequestHandler):
    seen: ClassVar[list[str]] = []

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def respond(self) -> None:
        Peer.seen.append(f"{self.command} {self.path}")
        self.send_response(500)
        self.end_headers()

    do_GET = do_POST = do_PATCH = do_PUT = do_DELETE = respond


@contextmanager
def silent_peer() -> Generator[str]:
    Peer.seen = []
    with HTTPServer(("127.0.0.1", 0), Peer) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()
    assert Peer.seen == [], f"context reads contacted a service: {Peer.seen}"


def snapshot(home: Path) -> list[tuple[str, bytes | None]]:
    return [(str(p.relative_to(home)), p.read_bytes() if p.is_file() else None) for p in sorted(home.rglob("*"))]


def run(argv: list[Any], env: dict[str, str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, env=env, cwd=cwd, capture_output=True, text=True, input="", timeout=10)


def document(result: subprocess.CompletedProcess[str], version: str) -> tuple[str, str, list[tuple[str, str]]]:
    """Split a successful read into its canonical topic, authored body and advertised next requests."""
    assert result.returncode == 0 and result.stderr == "", result
    match = HEADER.match(result.stdout)
    assert match and match[1] == version, result.stdout[:120]
    rest = result.stdout[match.end() :]
    rows: list[tuple[str, str]] = []
    if "\n## Next topics\n\n" in rest:
        rest, nav = rest.rsplit("\n## Next topics\n\n", 1)
        for line in nav.splitlines():
            row = re.fullmatch(r"- `([^`]+)` → (.+)", line)
            assert row, line
            rows.append((row[1], row[2]))
    return match[2], rest, rows


def expect_body(topic: str, served: str, authored: str) -> None:
    assert served == (authored if authored.endswith("\n") else authored + "\n"), (topic, served, authored)


def expected_rows(prefix: str, topics: Topics, path: str) -> list[tuple[str, str]]:
    names = aliases(topics)
    rows: list[tuple[str, str]] = []
    links: list[str] = topics[path][0].get("links", [])
    for link in links:
        target = names.get(link, link)
        address = "" if target == "index" else " " + target.removesuffix("/index")
        rows.append((prefix + address, topics[target][0]["when_to_read"]))
    return rows


def refused(result: subprocess.CompletedProcess[str], code: int = 2) -> str:
    assert result.returncode == code and result.stdout == "", result
    assert "Traceback" not in result.stderr
    return result.stderr


def check_slice(role: str) -> None:
    binary = ROOT / "target/debug" / f"winter-{role}"
    topics = sources()
    version = subprocess.check_output([binary, "--version"], text=True).split()[1]
    with tempfile.TemporaryDirectory() as tmp, silent_peer() as peer:
        home = Path(tmp)
        session = home / "blizzard/sessions.json"
        session.parent.mkdir()
        session.write_text(f'{{"{peer}/": "synthetic"}}')
        plain = {
            "HOME": tmp,
            "XDG_CONFIG_HOME": tmp,
            "PATH": "/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "BZ_HUB_URL": peer,
            "BZ_RUNNER_URL": peer,
            "BZ_HUB_TENANT": "ambient",
            "OTEL_EXPORTER_OTLP_ENDPOINT": peer,
            "OTEL_EXPORTER_OTLP_HEADERS": "x-test=trace",
        }
        worker = dict(
            plain,
            BLIZZARD_LEASE_ID="lease",
            BLIZZARD_LEASE_TOKEN="synthetic",
            BLIZZARD_RUNNER_URL=peer + "/runners/r1",
            BLIZZARD_TRACEPARENT="00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01",
            BZ_HOST_TOKEN="synthetic",
        )
        before = snapshot(home)
        root_help = run([binary, "--help"], plain, home)
        assert "\n  context\n" in root_help.stdout, root_help.stdout
        for base in (plain, worker):
            for invoked, prefix in [(None, f"winter-{role} context"), (f"winter {role}", f"winter {role} context")]:
                env = dict(base, **({"WINTER_INVOKED_AS": invoked} if invoked else {}))
                usage = f"Usage: {prefix} [OPTIONS] [TOPIC]"
                shown = run([binary, "context", "--help"], env, home)
                assert shown.returncode == 0 and shown.stderr == "", shown
                assert shown.stdout.startswith(usage + "\n\n") and shown.stdout.endswith("Options:\n  --help\n")
                omitted = run([binary, "context"], env, home)
                assert omitted.stdout == run([binary, "context", "index"], env, home).stdout
                for path, (_meta, body) in topics.items():
                    topic, served, rows = document(run([binary, "context", path], env, home), version)
                    assert topic == path
                    expect_body(path, served, body)
                    assert rows == expected_rows(prefix, topics, path), (path, rows)
                for alias, path in aliases(topics).items():
                    assert (
                        run([binary, "context", alias], env, home).stdout
                        == run([binary, "context", path], env, home).stdout
                    )
                hint = f"Run `{prefix}` to list available topics.\n"
                for bad in INVALID:
                    err = refused(run([binary, "context", bad], env, home))
                    assert err.startswith("Error: Invalid topic ") and bad in err and err.endswith(hint), err
                for name in UNKNOWN:
                    err = refused(run([binary, "context", name], env, home))
                    assert err == f"Error: No such topic '{name}'. {hint}", err
                for args, message in [
                    (["index", "overview"], "Got unexpected extra argument (overview)"),
                    (["--bogus"], "No such option '--bogus'."),
                    (["--topic", "index"], "No such option '--topic'."),
                ]:
                    err = refused(run([binary, "context", *args], env, home))
                    assert err == f"{usage}\nTry '{prefix} --help' for help.\n\nError: {message}\n", err
        assert snapshot(home) == before, "context reads changed the home directory"
    print(f"{role}: {len(topics)} topics read and refusals checked with a silent peer")


def offline() -> list[str]:
    """Prefix that removes network access when the host allows an unprivileged namespace."""
    unshare = shutil.which("unshare")
    probe = subprocess.run([unshare, "-rn", "true"], capture_output=True) if unshare else None
    return [unshare, "-rn"] if unshare and probe and probe.returncode == 0 else []


def crawl(start: list[Any], prefix: str, env: dict[str, str], cwd: Path, version: str) -> dict[str, str]:
    """Follow every advertised request from the root, returning each canonical topic's served body."""
    seen: dict[str, str] = {}
    queue = [prefix]
    while queue:
        command = queue.pop(0)
        assert command == prefix or command.startswith(prefix + " "), command
        args = command.removeprefix(prefix).split()
        topic, body, rows = document(run([*start, "context", *args], env, cwd), version)
        if topic in seen:
            continue
        seen[topic] = body
        queue.extend(cmd for cmd, _ in rows)
    return seen


def check_package(role: str, isolate: list[str]) -> None:
    topics = sources()
    other = "runner" if role == "hub" else "hub"
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        cache = home / "cache"
        subprocess.run(
            [ROOT / "scripts/fleet-cli-package", role], env=dict(os.environ, XDG_CACHE_HOME=str(cache)), check=True
        )
        (manifest,) = cache.rglob("component.toml")
        binary = manifest.parent / f"winter-{role}"
        launcher = home / "bin/winter"
        launcher.parent.mkdir()
        shutil.copy(LAUNCHER, launcher)
        work = home / "work"
        work.mkdir()
        (work / ".winterrc").write_text(f'[versions]\n{role}="{VERSION}"\n')
        empty = home / "empty-path"
        empty.mkdir()
        env = {
            "HOME": tmp,
            "XDG_CACHE_HOME": str(cache),
            "XDG_CONFIG_HOME": str(home / "config"),
            "XDG_DATA_HOME": str(home / "data"),
            "PATH": str(empty),
            "LANG": "C.UTF-8",
        }
        before = snapshot(home)
        version = run([*isolate, binary, "--version"], env, work).stdout.split()[1]
        assert version == VERSION
        assert run([*isolate, launcher, role, "--version"], env, work).stdout == f"winter-{role} {version}\n"
        assert run([*isolate, launcher, other, "--help"], env, work).returncode != 0, "the other role is installed"
        for start, prefix in [([binary], f"winter-{role} context"), ([launcher, role], f"winter {role} context")]:
            start = [*isolate, *start]
            served = crawl(start, prefix, env, work, version)
            assert set(served) == set(topics), set(served) ^ set(topics)
            for path, body in served.items():
                expect_body(path, body, topics[path][1])
            for alias, path in aliases(topics).items():
                assert (
                    run([*start, "context", alias], env, work).stdout
                    == run([*start, "context", path], env, work).stdout
                )
            err = refused(run([*start, "context", "nope"], env, work))
            assert err.endswith(f"Run `{prefix}` to list available topics.\n"), err
        assert snapshot(home) == before, "context reads changed session, configuration or cache locations"
    print(f"{role}: packaged alone; {len(topics)} topics followed directly and through the launcher")


def check_no_literal_copies() -> None:
    code = "\n".join(p.read_text() for p in (ROOT / "projects").rglob("*.rs"))
    for path, (_meta, body) in sources().items():
        lines = [line for line in body.splitlines() if len(line) > 40 and not line.startswith(("#", "|", "`", "<"))]
        assert lines, path
        for line in lines:
            assert line not in code, f"{path}: application code repeats `{line}`"


def check_rebuild() -> None:
    source = TOPICS / "overview.md"
    original = source.read_text()
    authored = sources()["overview"][1]
    marker = f"Rebuild probe {uuid.uuid4().hex}."
    build = ["cargo", "build", "--locked", "--offline", "-p", "winter-hub", "-p", "winter-runner"]
    try:
        source.write_text(original + f"\n{marker}\n")
        subprocess.run(build, cwd=ROOT, check=True)
        for role in ("hub", "runner"):
            with tempfile.TemporaryDirectory() as tmp:
                out = run([ROOT / "target/debug" / f"winter-{role}", "context", "overview"], {"HOME": tmp}, Path(tmp))
                _, body, _ = document(out, VERSION)
                assert body == authored + f"\n{marker}\n", body
    finally:
        source.write_text(original)
        subprocess.run(build, cwd=ROOT, check=True)
    for role in ("hub", "runner"):
        out = subprocess.check_output([ROOT / "target/debug" / f"winter-{role}", "context", "overview"], text=True)
        assert marker not in out
    print("rebuilt clients serve an edited source and drop it once restored")


def main() -> None:
    if not __debug__:
        raise RuntimeError("assertions required")
    mode, *roles = sys.argv[1:]
    if mode == "slice":
        for role in roles or ["hub", "runner"]:
            check_slice(role)
    elif mode == "full" and not roles:
        isolate = offline()
        print("network namespace:", "isolated" if isolate else "unavailable; the slice peer proves no requests")
        for role in ("hub", "runner"):
            check_package(role, isolate)
        check_no_literal_copies()
        check_rebuild()
    else:
        raise SystemExit("usage: context.py slice [hub|runner]... | full")


if __name__ == "__main__":
    main()
