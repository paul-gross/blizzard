"""Run after cargo build -p winter-hub. Add --reference to exercise the Python CLI too."""

import argparse
import json
import select
import shlex
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, NamedTuple

from native import comparable

ROOT = Path(__file__).resolve().parents[2]
HUB = [str(ROOT / "target/debug/winter-hub")]
REFERENCE = [str(ROOT / "tests/fleet-cli/reference"), "hub"]


class Call(NamedTuple):
    path: str
    response: Any
    method: str = "GET"
    body: Any = None
    door: str | None = None
    status: int = 200
    revision: str | None = None


def run(binary: list[str], args: str, script: list[Call]) -> tuple[int, str, str]:
    calls: list[tuple[str, str, object, str | None, str | None]] = []

    class Peer(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def respond(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            reply = script[len(calls)] if len(calls) < len(script) else Call("", {}, status=500)
            calls.append(
                (
                    self.path,
                    self.command,
                    json.loads(body) if body else None,
                    self.headers.get("X-Winter-Door"),
                    self.headers.get("If-Match"),
                )
            )
            self.send_response(reply.status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(reply.response).encode())

        do_GET = do_PATCH = do_POST = do_PUT = do_DELETE = respond

    with tempfile.TemporaryDirectory() as home, HTTPServer(("127.0.0.1", 0), Peer) as peer:
        url = f"http://127.0.0.1:{peer.server_port}"
        env = {
            "HOME": home,
            "XDG_CONFIG_HOME": home,
            "PATH": "/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "TZ": "UTC",
            "BZ_HUB_URL": url,
            "BZ_HUB_TENANT": "synthetic",
        }
        thread = threading.Thread(target=peer.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            proc = subprocess.run(
                [*binary, *shlex.split(args)], cwd=home, env=env, capture_output=True, input="", text=True, timeout=20
            )
        finally:
            peer.shutdown()
            thread.join()
    expected = [(c.path, c.method, c.body, c.door, c.revision) for c in script]
    assert calls == expected, (args, calls, expected, proc.stderr)
    err = comparable(proc.stderr.replace(url, "<hub>"), proc.returncode, native=binary == HUB)
    return proc.returncode, proc.stdout, err


def check(binary: list[str]) -> None:
    def case(args: str, calls: list[Call], stdout: str = "", code: int = 0, error: str = "") -> None:
        result = run(binary, args, calls)
        expected = (code, stdout, comparable(error, code, native=False))
        assert result == expected, (args, result, expected)

    project = {"project_id": "p1", "project_slug": "demo", "project_name": "Demo"}
    routine = {
        **project,
        "routine_id": "r1",
        "slug": "audit",
        "name": "Révision",
        "graph_name": "check",
        "default_scope_slug": "core",
        "effective_urgency": None,
        "created_at": "2026-01-01",
        "default_model": ["b", "a"],
        "default_effort": None,
        "default_harnesses": ["one", "two"],
        "default_urgency": "high",
        "retired": False,
        "revision": 1,
        "kept_by": [],
    }
    create = {
        "slug": "audit",
        "name": "Révision",
        "graph_name": "check",
        "default_scope_slug": "core",
        "default_model": ["b", "a"],
        "default_effort": None,
        "default_harnesses": ["one", "two"],
        "default_urgency": "high",
    }
    case(
        "routine create audit check core --name Révision --model b --model a --harnesses one --harnesses two "
        "--default-urgency high --project demo",
        [Call("/api/projects/demo/routines", routine, "POST", create, "cli", 201)],
        "minted routine r1\n",
    )
    patch: dict[str, object] = {"name": "Review", "default_model": [], "default_effort": None, "default_urgency": None}
    case(
        "routine edit r1 --name Review --clear model --clear effort --clear-default-urgency",
        [Call("/api/routines/r1", routine | patch, "PATCH", patch, "cli")],
        "routine r1 updated\n",
    )
    case(
        "routine edit r1 --model b --clear model",
        [],
        code=2,
        error="Error: --model and --clear model contradict each other\n",
    )
    case(
        "routine get r1 --json",
        [Call("/api/routines/r1", routine), Call("/api/routines/r1/scopes", ["core", "tools"])],
        json.dumps(dict(routine, scopes=["core", "tools"])) + "\n",
    )
    case(
        "cadence create daily --project demo",
        [Call("/api/projects/demo/cadences", {"detail": "missing rhythm"}, "POST", {"slug": "daily"}, "cli", 422)],
        code=1,
        error="Error: missing rhythm\n",
    )
    cadence: dict[str, object] = {
        **project,
        "cadence_id": "c1",
        "slug": "daily",
        "name": "Daily",
        "schedule": {"cron": "0 8 * * *", "zone": "UTC"},
        "spacing_minutes": None,
        "anchor": None,
        "chores": [],
        "attention": [],
        "next_moments": [],
        "errand_counts": {"due": 0, "running": 0, "waiting": 0, "stopped": 0},
        "created_at": "2026-01-01",
        "retired": False,
        "revision": 3,
    }
    lookup = Call("/api/cadences?include_retired=true&project=demo", [cadence])
    case(
        "cadence edit daily --project demo --zone Europe/Paris",
        [
            lookup,
            Call(
                "/api/cadences/c1",
                {"type": "urn:blizzard:problem:revision-conflict", "detail": "changed"},
                "PATCH",
                {"schedule": {"cron": "0 8 * * *", "zone": "Europe/Paris"}},
                "cli",
                409,
                "3",
            ),
        ],
        code=1,
        error="Error: cadence edit refused: changed\n",
    )
    case(
        "cadence chore edit daily missing --project demo",
        [lookup],
        code=1,
        error="Error: cadence 'daily' has no chore 'missing'\n",
    )
    report: dict[str, object] = {
        "ok": False,
        "tenants": [{"tenant_id": "t1", "name": "Demo", "ok": False, "entries": []}],
    }
    case(
        "graph sync --json",
        [Call("/api/admin/graphs/sync", report, "POST", {})],
        json.dumps(report) + "\n",
        1,
        "Error: one or more packaged graphs failed to reconcile\n",
    )
    finding = {
        **project,
        "routine_name": "audit",
        "introduced": None,
        "introduced_at": None,
        "first_observed_at": None,
        "note": None,
        "source": "routine",
        "severity": None,
        "raised_by_chunk_id": None,
        "exit": None,
        "finding_id": "f1",
        "scope_slug": "core",
        "class": "bug",
        "locus": "src/é",
        "summary": "missing",
        "live": True,
        "state": "live",
        "last_seen_at": None,
        "observed_count": 1,
    }
    second = dict(finding, finding_id="f2", note="again")
    path = "/api/findings?include_gone=true&scope=core&routine=audit&source=routine&project=demo&limit=1000"
    pages = [
        Call(path, {"findings": [finding], "next_cursor": "+/="}),
        Call(path + "&cursor=%2B%2F%3D", {"findings": [second], "next_cursor": None}),
    ]
    args = "finding list --include-gone --scope core --routine audit --source routine --project demo"
    case(args, pages, "f1  live  class=bug  src/é\nf2  live  class=bug  src/é  (again)\n")
    case(args + " --json", pages, json.dumps([finding, second]) + "\n")
    case(
        args + " --json",
        [pages[0], Call(pages[1].path, {"detail": "unavailable"}, status=503)],
        code=1,
        error="Error: unavailable\n",
    )
    case(
        "events --severity warning --since 2026-01-01 --limit 02 --project demo",
        [
            Call(
                "/api/events?severity=warning&since=2026-01-01T00%3A00%3A00%2B00%3A00&limit=2&project=demo",
                {"events": [], "next_cursor": None},
            )
        ],
        "no events\n",
    )
    row = {
        "id": 7,
        "recorded_at": "2026-01-02T00:00:00Z",
        "severity": "warning",
        "kind": "worker-lost",
        "runner_id": "r1",
        "runner_name": None,
        "chunk_id": "ch_a",
        "lease_id": None,
        "node_name": None,
        "message": "lost",
        "detail": None,
    }
    older = dict(row, id=6, message="older")
    events = "/api/events?kind=worker-lost&limit=1000"
    event_pages = [
        Call(events, {"events": [row], "next_cursor": "+/="}),
        Call(events + "&cursor=%2B%2F%3D", {"events": [older], "next_cursor": None}),
    ]
    case(
        "events --all --kind worker-lost --json",
        event_pages,
        json.dumps([row, older]) + "\n",
    )
    case(
        "events --kind worker-lost --limit 1",
        [Call("/api/events?kind=worker-lost&limit=1", {"events": [row], "next_cursor": "more"})],
        "2026-01-02T00:00:00Z  warning  worker-lost runner=r1 chunk=ch_a  lost\nnext cursor: more\n",
    )
    counts = {"counts": [{"key": "lib/é", "count": 3, "graph_name": None, "node_name": None}]}
    query = (
        "/api/analytics/counts/files?graph_id=g&source=hub&since=2026-01-01T00%3A00%3A00%2B00%3A00"
        "&extractor_version=v1&tool=edit&subject_prefix=lib%2F&node_id=n&harness_id=h"
        "&harness_version=2&model=m&effort=high&project=demo&limit=1"
    )
    args = (
        "analytics summary counts-files --graph g --source hub --since 2026-01-01T01:00:00+01:00 "
        "--extractor-version v1 --tool edit --subject-prefix lib/ --node n --harness-id h "
        "--harness-version 2 --model m --effort high --project demo --limit 01"
    )
    case(args, [Call(query, counts)], "lib/é: 3\ntop at most 1 paths; other paths may be omitted\n")
    case(args + " --json", [Call(query, counts)], json.dumps(counts) + "\n")
    case(
        "analytics summary spend-models --tool edit",
        [],
        code=2,
        error="Error: --tool does not apply to dataset 'spend-models'\n",
    )
    case(
        "analytics summary spend-chunks --cursor +/ --limit 2",
        [Call("/api/analytics/spend/chunks?cursor=%2B%2F&limit=2", {"spend": [], "next_cursor": "more"})],
        "no chunk spend rollups\n",
    )


def project_lookup() -> None:
    """Without ``--project`` the native client reads the tenant's projects, acts in the only one, and refuses before any
    write when the tenant holds none or several."""

    def project(key: str) -> dict[str, object]:
        return {
            "project_id": f"p{key}",
            "slug": f"slug{key}",
            "name": f"Name {key}",
            "description": "",
            "color": "#112233",
            "enabled": True,
            "revision": 1,
            "created_at": "2026-01-01",
        }

    scope: dict[str, object] = {
        "project_id": "p1",
        "project_slug": "slug1",
        "project_name": "Name 1",
        "slug": "core",
        "description": "Core",
        "retired": False,
        "revision": 2,
        "created_at": "2026-01-01",
    }
    one, several, none = (
        Call("/api/projects", {"projects": rows}) for rows in ([project("1")], [project("1"), project("2")], [])
    )
    scopes = "/api/projects/p1/scopes"
    described = {"description": "Core"}
    conflict = {"type": "urn:blizzard:problem:revision-conflict", "detail": "changed"}
    commands: list[tuple[str, Call, str]] = [
        (
            "scope create core --description Core",
            Call(scopes, scope, "POST", {"slug": "core"} | described, "cli", 201),
            "scope core ready\n",
        ),
        (
            "scope edit core --description Core",
            Call(scopes + "/core", scope, "PATCH", described, "cli"),
            "scope core updated\n",
        ),
        (
            "scope enable core",
            Call(scopes + "/core/enable", scope, "POST", {}, "cli", 202),
            "scope core is now enabled\n",
        ),
        (
            "scope retire core",
            Call(scopes + "/core/retire", scope | {"retired": True}, "POST", {}, "cli", 202),
            "scope core is now retired\n",
        ),
        (
            "scope get core",
            Call(scopes + "/core", scope),
            "core  enabled\ndescription Core\nrevision 2\ncreated 2026-01-01\n",
        ),
    ]
    for args, call, stdout in commands:
        assert run(HUB, args, [one, call]) == (0, stdout, ""), args
        if call.door and "create" not in args:
            refused = call._replace(response=conflict, status=409)
            assert run(HUB, args, [one, refused]) == (1, "", "Error: changed\n"), args
    routine: dict[str, object] = {
        "slug": "audit",
        "graph_name": "check",
        "default_scope_slug": "core",
        "default_model": [],
        "default_harnesses": [],
        "default_effort": None,
    }
    proposal: dict[str, object] = {"title": "Title", "class": "bug", "body": "", "findings": ["f1"]}
    denied: dict[str, object] = {"detail": "denied"}
    creates = [
        ("routine create audit check core", Call("/api/projects/p1/routines", denied, "POST", routine, "cli", 403)),
        (
            "garden-proposal create --class bug --title Title --body-file /dev/null --finding f1",
            Call("/api/projects/p1/garden-proposals", denied, "POST", proposal, None, 403),
        ),
    ]
    targets = [*((args, call._replace(response=denied, status=403)) for args, call, _ in commands), *creates]
    for args, call in targets:
        # A refusal after the lookup is the hub's, and a named project is used as given without one.
        assert run(HUB, args, [one, call]) == (1, "", "Error: denied\n"), args
        named = call._replace(path=call.path.replace("/p1/", "/demo/"))
        assert run(HUB, args + " --project demo", [named]) == (1, "", "Error: denied\n"), args
    hint = "Error: this tenant holds several projects\ntip: name the one to act in with --project <id|slug>\n"
    rows = "its projects:\n  p1  slug1  Name 1\n  p2  slug2  Name 2\n"
    for args, _ in targets:
        assert run(HUB, args, [several]) == (1, "", comparable(hint + rows, 1, native=False)), args
        assert run(HUB, args, [none]) == (1, "", comparable(hint, 1, native=False)), args


def interrupted_stream() -> None:
    """The consumer must see complete rows before EOF, but never a torn final row."""
    first = '{"name":"雪"}\n'.encode()
    release = threading.Event()
    paths: list[str] = []

    class Stream(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            paths.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("Connection", "close")
            self.end_headers()
            # Split a multibyte character across HTTP chunks.
            for byte in first:
                self.wfile.write(b"1\r\n" + bytes([byte]) + b"\r\n")
            if release.wait(10):
                self.wfile.write(b'20\r\n{"partial":')

    with tempfile.TemporaryDirectory() as home, HTTPServer(("127.0.0.1", 0), Stream) as peer:
        env = {"HOME": home, "BZ_HUB_URL": f"http://127.0.0.1:{peer.server_port}"}
        thread = threading.Thread(target=peer.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            with subprocess.Popen(
                [*HUB, "analytics", "events", "--ndjson"],
                cwd=home,
                env=env,
                stdout=subprocess.PIPE,  # drained-pipe: this spawn reads its own stdout
                stderr=subprocess.PIPE,
            ) as proc:
                try:
                    assert proc.stdout is not None
                    assert select.select([proc.stdout], [], [], 5)[0], "first row buffered until EOF"
                    assert proc.stdout.readline() == first
                    release.set()
                    rest, error = proc.communicate(timeout=10)
                    assert proc.returncode == 1 and not rest and b"reading NDJSON" in error, (rest, error)
                finally:
                    release.set()
                    proc.kill()
        finally:
            peer.shutdown()
            thread.join()
    assert paths == ["/api/analytics/events/ndjson"], paths


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", action="store_true")
    options = parser.parse_args()
    if options.reference:
        check(REFERENCE)
    check(HUB)
    project_lookup()
    interrupted_stream()
