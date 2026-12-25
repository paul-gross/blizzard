"""Read the usage guide packaged in each Rust client against its authored Markdown, offline and without side effects.

`slice ROLE...` runs the built clients with every service, tracing and worker surface pointed at a peer that must stay
silent. `full` packages one role at a time, reads every advertised topic directly and through the launcher from outside
the checkout, then proves a source edit reaches the rebuilt clients.
"""

import json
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
from typing import Any, ClassVar, NamedTuple

import yaml

ROOT = Path(__file__).resolve().parents[2]
TOPICS = ROOT / "projects/fleet-cli-core/context/topics"
LAUNCHER = ROOT / "target/fleet/launcher/debug/winter"
VERSION = tomllib.loads((ROOT / "Cargo.toml").read_text())["workspace"]["package"]["version"]
TRAILER = re.compile(r"\n<!-- source: builtin; cli_version: (\S+); topic: (\S+) -->\n\Z")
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
UNKNOWN = ["nope", "work/missing", "artifact", "spec", "plan", "prompt", "artifact/spec", "graph"]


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
    assert result.stdout.startswith("# "), result.stdout[:120]
    match = TRAILER.search(result.stdout)
    assert match and match[1] == version, result.stdout[-120:]
    rest = result.stdout[: match.start()]
    rows: list[tuple[str, str]] = []
    if "\n## Next topics\n\n" in rest:
        rest, nav = rest.rsplit("\n## Next topics\n\n", 1)
        for line in nav.splitlines():
            row = re.fullmatch(r"- `([^`]+)` → (.+)", line)
            assert row, line
            rows.append((row[1], row[2]))
    return match[2], rest, rows


def expect_body(topic: str, served: str, authored: str) -> None:
    authored = authored.lstrip("\r\n")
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
        assert "\n  context " in root_help.stdout, root_help.stdout
        for base in (plain, worker):
            for invoked, prefix in [(None, f"winter-{role} context"), (f"winter {role}", f"winter {role} context")]:
                env = dict(base, **({"WINTER_INVOKED_AS": invoked} if invoked else {}))
                usage = f"Usage: {prefix} [OPTIONS] [TOPIC]"
                shown = run([binary, "context", "--help"], env, home)
                assert shown.returncode == 0 and shown.stderr == "", shown
                assert shown.stdout.startswith("Read built-in guides by topic\n\n"), shown.stdout
                assert f"\n\n{usage}\n\nArguments:\n  [TOPIC]  The guide to print," in shown.stdout, shown.stdout
                listing = run([binary, "context", "topics"], env, home)
                assert listing.returncode == 0 and listing.stderr == "", listing
                listed = [re.split(r"\s{2,}", line, maxsplit=1) for line in listing.stdout.splitlines()]
                expected = sorted(
                    (f"{prefix} {path.removesuffix('/index')}", meta["when_to_read"])
                    for path, (meta, _body) in topics.items()
                    if path != "index"
                )
                assert sorted((c, w) for c, w in listed) == expected, listing.stdout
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
                tail = f"{usage}\nFor help, run '{prefix} --help'.\n"
                listing = f"tip: run '{prefix}' to list the guides\n"
                for bad in INVALID:
                    err = refused(run([binary, "context", bad], env, home))
                    assert err.startswith("error: invalid guide ") and bad in err, err
                    assert err.endswith(listing + tail), err
                for name in UNKNOWN:
                    err = refused(run([binary, "context", name], env, home))
                    assert err.startswith(f"error: unknown guide '{name}'\ntip: "), err
                    assert err.endswith(tail), err
                for args, message in [
                    (["index", "overview"], "unexpected argument 'overview'"),
                    (["--bogus"], "unknown option '--bogus'"),
                    (["--topic", "index"], "unknown option '--topic'"),
                ]:
                    err = refused(run([binary, "context", *args], env, home))
                    assert err == f"error: {message}\n{tail}", err
        assert snapshot(home) == before, "context reads changed the home directory"
    print(f"{role}: {len(topics)} topics read and refusals checked with a silent peer")


def offline() -> list[str]:
    """Prefix that removes network access when the host allows an unprivileged namespace."""
    unshare = shutil.which("unshare")
    probe = subprocess.run([unshare, "-rn", "true"], capture_output=True) if unshare else None
    return [unshare, "-rn"] if unshare and probe and probe.returncode == 0 else []


def crawl(
    start: list[Any], prefix: str, env: dict[str, str], cwd: Path, version: str, entry: str = ""
) -> dict[str, str]:
    """Follow every advertised request from `entry` (the root by default), returning each canonical topic's body."""
    seen: dict[str, str] = {}
    queue = [f"{prefix} {entry}".rstrip()]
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


class Install(NamedTuple):
    home: Path
    binary: Path
    launcher: Path
    work: Path
    env: dict[str, str]


@contextmanager
def installed(role: str | None) -> Generator[Install]:
    """A temporary home outside the checkout holding the launcher and, when `role` is set, that one packaged role."""
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        assert not home.is_relative_to(ROOT)
        cache = home / "cache"
        binary = home / "absent"
        if role:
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
        pins = "".join(f'{r}="{VERSION}"\n' for r in ("hub", "runner"))
        (work / ".winterrc").write_text(f"[versions]\n{pins}")
        empty = home / "empty-path"
        empty.mkdir()
        env = {
            "HOME": tmp,
            "XDG_CACHE_HOME": str(cache),
            "XDG_CONFIG_HOME": str(home / "config"),
            "XDG_DATA_HOME": str(home / "data"),
            "PATH": str(empty),
            "WINTER_OFFLINE": "1",
            "LANG": "C.UTF-8",
        }
        yield Install(home, binary, launcher, work, env)


def check_package(role: str, isolate: list[str]) -> dict[str, str]:
    topics = sources()
    other = "runner" if role == "hub" else "hub"
    with installed(role) as (home, binary, launcher, work, env):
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
            for path in topics:
                # Every address on its own, not only those the crawl happened to reach first.
                onward = crawl(start, prefix, env, work, version, path)
                assert path in onward and all(onward[p] == served[p] for p in onward), path
            for alias, path in aliases(topics).items():
                assert (
                    run([*start, "context", alias], env, work).stdout
                    == run([*start, "context", path], env, work).stdout
                )
            err = refused(run([*start, "context", "nope"], env, work))
            assert err.startswith("error: unknown guide 'nope'\ntip: "), err
            assert err.endswith(f"\nFor help, run '{prefix} --help'.\n"), err
        assert snapshot(home) == before, "context reads changed session, configuration or cache locations"
    print(f"{role}: packaged alone; {len(topics)} topics followed directly and through the launcher")
    return served


FIXTURE = {
    "<tenant-id>": "tenant-fixture",
    "<project-id-or-slug>": "project-fixture",
    "<chunk-id>": "chunk-fixture",
}
# The only factory commands the walkthrough may run, as spelled after `winter hub`.
ALLOWED = {("chunk", "get")}


class Hub(BaseHTTPRequestHandler):
    """The binding's hub: answers its own version and one chunk of the bound project, recording every request."""

    seen: ClassVar[list[tuple[str, str, str | None, bool]]] = []
    chunk: ClassVar[dict[str, Any]] = {}

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def respond(self) -> None:
        tenant = self.headers.get("X-Winter-Tenant")
        Hub.seen.append((self.command, self.path, tenant, bool(self.headers.get("Authorization"))))
        ok = self.command == "GET" and tenant == FIXTURE["<tenant-id>"]
        reply: tuple[int, Any] = (404, {"detail": "not found"})
        if ok and self.path == f"/api/chunks/{FIXTURE['<chunk-id>']}":
            reply = (200, Hub.chunk)
        elif ok and self.path == "/api/health":
            reply = (200, {"status": "ok", "version": "99.0.0"})
        raw = json.dumps(reply[1]).encode()
        self.send_response(reply[0])
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    do_GET = do_POST = do_PATCH = do_PUT = do_DELETE = respond


@contextmanager
def controlled_hub() -> Generator[str]:
    from successes import sample  # the response shape the hub's own contract declares

    doc = json.loads((ROOT / "openapi/hub.openapi.json").read_text())
    schemas = doc["components"]["schemas"]
    Hub.chunk = dict(
        sample({"$ref": "#/components/schemas/ChunkDetail"}, schemas),
        chunk_id=FIXTURE["<chunk-id>"],
        project_id=FIXTURE["<project-id-or-slug>"],
        project_slug=FIXTURE["<project-id-or-slug>"],
        current_node_name="delivery",
        awaiting_external_merge=True,
    )
    Hub.seen = []
    with HTTPServer(("127.0.0.1", 0), Hub) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


def adoption_fragments(connection: str) -> tuple[str, str]:
    """The eager entry and binding exactly as the served `connection` topic documents them."""
    (block,) = re.findall(r"```markdown\n(.*?)```", connection, re.S)
    entry, binding = block.split("<!-- Separate workspace-owned binding: context/project/factory.md -->\n")
    return entry, binding


def binding_facts(binding: str) -> dict[str, str]:
    rows = re.findall(r"^\| ([^|]+?) +\| ([^|]+?) +\|$", binding, re.M)
    return {k: v for k, v in rows if k != "Fact" and not k.startswith("-")}


def follow(start: list[Any], prefix: str, route: list[str], env: dict[str, str], cwd: Path) -> dict[str, str]:
    """Read each topic of `route` only through a request the previous topic advertised."""
    bodies: dict[str, str] = {}
    command = prefix
    for i, want in enumerate(route):
        topic, body, rows = document(run([*start, *command.split()[2:]], env, cwd), VERSION)
        assert topic == want, (command, topic)
        bodies[topic] = body
        if i + 1 < len(route):
            nxt = route[i + 1]
            leaf = nxt.removesuffix("/index")
            advertised = [cmd for cmd, _ in rows if cmd == f"{prefix} {leaf}"]
            assert advertised, f"{topic} does not advertise {nxt}: {rows}"
            command = advertised[0]
    return bodies


def check_walkthrough(isolate: list[str]) -> None:
    """Diagnose a chunk's delivery from a workspace's eager entry with only the hub client installed."""
    route = ["index", "connection", "work/index", "work/inspect", "delivery"]
    with installed("hub") as (home, _binary, launcher, work, env), controlled_hub() as hub:
        start = [*isolate, launcher, "hub"]
        prefix = "winter hub context"
        connection = document(run([*start, "context", "connection"], env, work), VERSION)[1]
        entry, binding = adoption_fragments(connection)
        for placeholder, value in FIXTURE.items():
            binding = binding.replace(placeholder, value)
        binding = binding.replace("https://factory.example.invalid", hub)
        workspace = work / "workspace"  # the operator-supplied client selection sits above it
        (workspace / "context/project").mkdir(parents=True)
        (workspace / "AGENTS.md").write_text(entry)
        (workspace / "context/project/factory.md").write_text(binding)
        session = home / "config/blizzard/sessions.json"
        session.parent.mkdir(parents=True)
        session.write_text(json.dumps({f"{hub}/": "synthetic-fixture-session"}))
        env = dict(env, PWD=str(workspace))
        assert not (workspace / ".git").exists() and not any(str(ROOT) in v for v in env.values())

        # Participation, not authority; a prose binding, not configuration the client reads.
        flat = " ".join(entry.split())
        assert "Participation grants neither operator authority nor a fleet-worker assignment" in flat
        assert "context/project/factory.md" in flat and "`winter hub context`" in flat
        facts = binding_facts(binding)
        assert facts["Hub"] == hub and "no committed token" in facts["Authentication"]
        tenant, project = (s.strip() for s in facts["Tenant / project"].split("/"))
        assert (tenant, project) == (FIXTURE["<tenant-id>"], FIXTURE["<project-id-or-slug>"])
        assert not re.search(r"(?i)token\s*[:=]|bearer |ghp_|github_pat_", entry + binding)

        before = snapshot(home)
        bodies = follow(start, prefix, route, env, workspace)
        assert "reads nothing from a hub, a runner or your workspace" in " ".join(bodies["index"].split())
        assert Hub.seen == [], f"context reads contacted the hub: {Hub.seen}"

        # The one allowlisted read the served guide marks for a controlled scenario.
        examples = re.findall(
            r"<!-- context-example: read-only-fixture -->\n\n```sh\n(.*?)\n```", bodies["connection"], re.S
        )
        assert len(examples) == 1, examples
        argv = examples[0].split()
        assert argv[:2] == ["winter", "hub"] and tuple(argv[2:4]) in ALLOWED, argv
        argv = [hub if a == "https://factory.example.invalid" else FIXTURE.get(a, a) for a in argv]
        assert not any(a.startswith("<") for a in argv), argv
        # The factory call needs the loopback hub, so it runs outside the network namespace.
        # Its own tenant and hub win over a client whose defaults name others.
        elsewhere = dict(env, BZ_HUB_TENANT="another-tenant", BZ_HUB_URL="http://127.0.0.1:9")
        shown = run([launcher, *argv[1:], "--json"], elsewhere, workspace)
        assert shown.returncode == 0 and shown.stderr == "", shown
        chunk = json.loads(shown.stdout)
        assert chunk["project_id"] == project, "the chunk is outside the bound project"
        assert chunk["current_node_name"] == "delivery" and chunk["awaiting_external_merge"] is True
        assert Hub.seen == [("GET", f"/api/chunks/{FIXTURE['<chunk-id>']}", tenant, True)], Hub.seen
        # The guide describes the client, never the hub: its version is the client's, not the hub's.
        assert f"cli_version: {VERSION};" in run([*start, "context"], env, workspace).stdout
        assert "99.0.0" not in "".join(bodies.values())
        assert snapshot(home) == before, "the walkthrough wrote outside its own inputs"
    print(f"hub alone: {' → '.join(route)} then one scoped GET; delivery evidence read under the binding")


def check_missing_setup(isolate: list[str]) -> None:
    """Without a binding, the guide's setup request is the stop; without a client, the launcher refuses and installs nothing."""
    with installed("hub") as (home, _binary, launcher, work, env), controlled_hub():
        workspace = work / "workspace"  # the operator-supplied client selection sits above it
        workspace.mkdir()
        start = [*isolate, launcher, "hub"]
        connection = document(run([*start, "context", "connection"], env, workspace), VERSION)[1]
        entry, _ = adoption_fragments(connection)
        (workspace / "AGENTS.md").write_text(entry)
        assert not (workspace / "context/project/factory.md").exists()
        flat = " ".join(connection.split())
        for request in [
            "If the binding, the sign-in or the client your task needs is missing, stop and ask the operator to supply it.",
            "Do not substitute localhost, search sibling checkouts for an executable or credentials, install a dependency,"
            " start a daemon or enroll a runner to make a read work.",
        ]:
            assert request in flat, request
        assert "ask the operator to supply it; do not install, scan siblings, or substitute localhost" in " ".join(
            entry.split()
        )
        # With no hub named, the walkthrough issues no factory command at all.
        assert Hub.seen == []
    for absent, present in [("hub", "runner"), ("runner", "hub"), ("hub", None)]:
        with installed(present) as (home, _binary, launcher, work, env):
            before = snapshot(home)
            missing = run([*isolate, launcher, absent, "context"], env, work)
            assert missing.returncode != 0 and missing.stdout == "", missing
            # The launcher names the missing client and where it belongs instead of fetching one.
            assert missing.stderr.startswith(f"winter: cannot run {absent}: version {VERSION} "), missing
            assert "is not cached; expected" in missing.stderr, missing
            assert snapshot(home) == before, f"a missing {absent} client changed {home}"
            assert not list((home / "cache").rglob(f"winter-{absent}")), f"the launcher installed {absent}"
    print("missing binding stops at the guide's setup request; a missing client is refused with nothing installed")


def check_runner_host(isolate: list[str], hub_served: dict[str, str]) -> None:
    """A runner-only host reads `workers` and everything onward with no hub client and no lease."""
    with installed("runner") as (_home, _binary, launcher, work, env):
        assert not any(k.startswith(("BLIZZARD_", "BZ_")) for k in env)
        start = [*isolate, launcher, "runner"]
        onward = crawl(start, "winter runner context", env, work, VERSION, "workers")
        assert {"workers", "delivery", "runner-hosts"} <= set(onward), set(onward)
        for path, body in onward.items():
            assert body == hub_served[path], f"{path} differs between the roles"
    print(f"runner alone: workers and {len(onward) - 1} onward topics served without a hub client or lease")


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
                assert body == authored.lstrip("\r\n") + f"\n{marker}\n", body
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
        served = {role: check_package(role, isolate) for role in ("hub", "runner")}
        assert served["hub"] == served["runner"], "the roles serve different topics"
        check_walkthrough(isolate)
        check_missing_setup(isolate)
        check_runner_host(isolate, served["hub"])
        check_no_literal_copies()
        check_rebuild()
    else:
        raise SystemExit("usage: context.py slice [hub|runner]... | full")


if __name__ == "__main__":
    main()
