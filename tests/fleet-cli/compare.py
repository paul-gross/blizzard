"""One private peer and home per process. The expected call script is independent of both implementations."""

import json
import os
import re
import socketserver
import subprocess
import sys
import tempfile
import threading
import tomllib
from collections.abc import Generator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, NamedTuple

from inventory import HERE, ROOT, ledger, reconcile, spellings
from native import comparable

WIRE = json.loads((HERE / "wire.json").read_text())
LAUNCHER = ROOT / "target/fleet/launcher/debug/winter"
VERSION = tomllib.loads((ROOT / "Cargo.toml").read_text())["workspace"]["package"]["version"]
REFERENCE = ROOT / "tests/fleet-cli/reference"
USER = "urn:blizzard:problem:"
HOST: dict[str, Any] = {
    "runner_id": "r1",
    "name": "local",
    "state": "serving",
    "served": True,
    "halted_reasons": [],
    "pause": None,
    "throttle": None,
    "bindings": [],
    "agents_in_use": 0,
    "max_agents": 1,
    "start_failure": None,
}
RELEASE: dict[str, Any] = {
    "runner_id": "r1",
    "runner_name": "local",
    "local_paused": False,
    "hub_paused": False,
    "paused": False,
}
HUB = [
    "text",
    "json",
    "usage",
    "trace",
    "error-trace",
    "suppressed",
    "late",
    "typed",
    "invalid",
    "transport",
    "tenant",
    "tenant-legacy",
    "tenant-lookup-bad",
    "tenant-selected",
    "tenant-unselected",
    "unknown",
    "auth",
    "uncoded401",
    "uncoded403",
    "project",
    "flag",
    "validation",
    "no-session",
    "redirect",
]
RUNNER = [
    "start",
    "usage",
    "conflict",
    "socket",
    "dir-env",
    "url-explicit",
    "actor",
    "by-id",
    "hub-pause",
    "null-id",
    "empty",
    "multiple",
    "ambiguous",
    "missing",
    "starting",
    "halted",
    "discover-invalid",
    "discover-typed",
    "invalid",
    "typed",
    "refusal",
    "lost",
    "trace",
    "error-trace",
    "suppressed",
    "transport",
]


type Script = list[tuple[str, int, Any]]
type Event = tuple[str, str, dict[str, str], Any]
type World = tuple[subprocess.CompletedProcess[bytes], str, list[Event], list[Any], Script, int]


class Exchange(NamedTuple):
    command: str
    args: list[str]
    path: str
    response: Any
    status: int = 200
    method: str = "GET"
    body: Any = None
    door: bool = False


FORGE: dict[str, Any] = {
    "forge_id": "sample",
    "slug": "sample",
    "name": "sample",
    "kind": "github",
    "api_base": "https://forge.example",
    "web_base": None,
    "web_origin": "https://forge.example",
    "rate_reserve_watching_pct": 30,
    "rate_reserve_sweeping_pct": 60,
    "attempt_timeout_seconds": None,
    "retry_delays_seconds": None,
    "revision": 2,
    "created_at": "sample",
    "created_by": "sample",
    "created_by_name": None,
    "retired": False,
    "repositories": [],
    "work_sources": [],
    "offered": [],
    "landing_policies": [],
    "budgets": [],
}

SOURCE: dict[str, Any] = {
    "work_source_id": "sample",
    "slug": "sample",
    "name": "sample",
    "annotate": False,
    "edit": True,
    "provider": "github",
    "locator": "user/project",
    "forge_id": "sample",
    "forge_slug": "sample",
    "forge_name": "sample",
    "revision": 2,
    "created_at": "sample",
    "created_by": "sample",
    "created_by_name": None,
    "retired": False,
    "built_in": False,
    "credential_id": None,
    "credential_slug": None,
    "credential_name": None,
    "held_for_seconds": 0,
    "timeout_seconds": 2.5,
}


def exchanges(role: str) -> Generator[Exchange]:
    """Independent wire examples. Refusals exercise only the path through the first refused request."""
    denied = {"type": USER + "flag-off", "detail": "disabled"}
    if role == "runner":
        yield Exchange(
            "pause",
            ["--by", "the operator"],
            "/api/runner",
            dict(RELEASE, paused=True, local_paused=True),
            method="PATCH",
            body={"paused": True, "by": "the operator"},
        )
        yield Exchange("status", [], "/api/runner", denied, 403)
        yield Exchange("settings get", [], "/api/settings", denied, 403)
        yield Exchange("transcript list", ["sample"], "/api/chunks/sample/transcripts", denied, 403)
        yield Exchange("transcript get", ["sample", "seg"], "/api/chunks/sample/transcripts/seg", denied, 403)
        return

    reserve = ["--rate-reserve-watching", "30", "--rate-reserve-sweeping", "60"]
    yield Exchange(
        "forge create",
        ["sample", "--kind", "github", "--api-base", "https://forge.example", *reserve, "--json"],
        "/api/forges",
        FORGE,
        status=201,
        method="POST",
        body={
            "slug": "sample",
            "name": None,
            "kind": "github",
            "api_base": "https://forge.example",
            "web_base": None,
            "rate_reserve_watching_pct": 30,
            "rate_reserve_sweeping_pct": 60,
        },
        door=True,
    )
    for options, body in (
        (reserve, {"rate_reserve_watching_pct": 30, "rate_reserve_sweeping_pct": 60}),
        (
            ["--clear-rate-reserve-watching", "--clear-rate-reserve-sweeping"],
            {"rate_reserve_watching_pct": None, "rate_reserve_sweeping_pct": None},
        ),
        (["--clear-rate-reserve-watching"], {"rate_reserve_watching_pct": None}),
    ):
        yield Exchange(
            "forge edit",
            ["sample", *options, "--json"],
            "/api/forges/sample",
            FORGE,
            method="PATCH",
            body=body,
            door=True,
        )
    reads = ["--held-for", "0", "--timeout", "2.5"]
    yield Exchange(
        "source create",
        ["sample", "--provider", "github", "--locator", "user/project", "--forge", "sample", *reads, "--json"],
        "/api/work-sources",
        SOURCE,
        status=201,
        method="POST",
        body={
            "slug": "sample",
            "provider": "github",
            "locator": "user/project",
            "forge": "sample",
            "annotate": False,
            "held_for_seconds": 0,
            "timeout_seconds": 2.5,
        },
        door=True,
    )
    for options, body in (
        (reads, {"held_for_seconds": 0, "timeout_seconds": 2.5}),
        (["--clear", "held-for", "--clear", "timeout"], {"held_for_seconds": None, "timeout_seconds": None}),
        (["--timeout", "2.5", "--clear", "held-for"], {"timeout_seconds": 2.5, "held_for_seconds": None}),
    ):
        yield Exchange(
            "source edit",
            ["sample", *options, "--json"],
            "/api/work-sources/sample",
            SOURCE,
            method="PATCH",
            body=body,
            door=True,
        )
    registry = WIRE["RunnerRegistryView"]
    yield Exchange("runner get", ["sample", "--json"], "/api/runners/sample", registry)
    yield Exchange("runner list", ["--all", "--json"], "/api/runners?include_retired=true", {"runners": [registry]})
    yield Exchange("runner pause", ["sample", "--json"], "/api/runners/sample/pause", registry, method="POST", body={})
    yield Exchange(
        "question list", ["--project", "alpha +", "--json"], "/api/questions?project=alpha+%2B", [WIRE["QuestionView"]]
    )
    yield Exchange(
        "question answer",
        ["sample", "yes please", "--json"],
        "/api/questions/sample/answers",
        {"won": True, "question_id": "sample", "answer": "yes please", "answered_by": "op", "answered_at": "sample"},
        status=201,
        method="POST",
        body={"answer": "yes please"},
    )
    for command, collection in {
        "chunk": "chunks",
        "credential": "credentials",
        "finding": "findings",
        "flow": "flows",
        "forge": "forges",
        "garden-proposal": "garden-proposals",
        "graph": "graphs",
        "project": "projects",
        "repo": "repositories",
        "routine": "routines",
        "run": "runs",
        "runner-host": "hosts",
        "secret": "secrets",
        "source": "work-sources",
        "urgency": "urgencies",
    }.items():
        yield Exchange(f"{command} get", ["sample"], f"/api/{collection}/sample", denied, 403)
    yield Exchange("scope get", ["sample", "--project", "demo"], "/api/projects/demo/scopes/sample", denied, 403)
    yield Exchange("chunk transcript get", ["sample", "seg"], "/api/chunks/sample/transcripts/seg", denied, 403)
    yield Exchange("chunk transcript list", ["sample"], "/api/chunks/sample/transcripts", denied, 403)
    for command in ("chunk pm", "chunk work-items"):
        yield Exchange(command, ["sample"], "/api/chunks/sample/work-items", denied, 403)
    yield Exchange(
        "cadence get", ["daily", "--project", "demo"], "/api/cadences?include_retired=true&project=demo", denied, 403
    )
    for command, route in {
        "admin settings get": "admin/settings",
        "backlog get": "backlog?limit=1000",
        "queue get": "queue?limit=1000",
        "settings get": "settings",
        "chunk list": "chunks?limit=1000",
        "graph list": "graphs",
        "member list": "members",
        "invite list": "invitations",
        "scope list": "scopes",
        "project list": "projects",
        "routine list": "routines",
        "cadence list": "cadences",
    }.items():
        yield Exchange(command, [], f"/api/{route}", denied, 403)


def plan(role: str, case: str, base: str) -> tuple[list[str], Script, int]:
    if role == "hub":
        args = ["status"]
        if case == "usage":
            return [*args, "--bogus"], [], 2
        if case == "transport":
            return args, [], 1
        if case == "no-session":
            args += ["--hub-url", base + "/"]
        filt = case in ("json", "text", "trace", "late")
        if filt:
            args += ["--project", "discard", "--project", "alpha +~*", "--tenant", "selected"]
        if case == "json":
            args += ["--json"]
        project = "project=alpha+%2B~%2A" if filt else ""
        chunks = "/api/chunks?" + (project + "&" if filt else "") + "limit=1000"
        page = {"chunks": [WIRE["ChunkSummary"]], "next_cursor": "next/+", "board_done_policy": None}
        calls: Script = [
            (chunks, 200, page),
            (
                chunks + "&cursor=next%2F%2B",
                200,
                dict(page, next_cursor=None, chunks=[dict(WIRE["ChunkSummary"], chunk_id="second")]),
            ),
            (
                "/api/runners",
                200,
                {"runners": [WIRE["RunnerRegistryView"]], "extra": [None, 147573952589676412929, 0.09274584338014791]},
            ),
            ("/api/questions" + ("?" + project if filt else ""), 200, [WIRE["QuestionView"]]),
            (
                "/api/spend?since=1970-01-01T00%3A00%3A00%2B00%3A00" + ("&" + project if filt else ""),
                200,
                WIRE["FleetSpendView"],
            ),
        ]
        if case in ("late", "error-trace"):
            return args, [*calls[:-1], (calls[-1][0], 503, {"detail": "offline"})], 1
        if case in ("invalid", "typed"):
            return args, [(chunks, 200, b"bad-secret" if case == "invalid" else dict(page, chunks="bad-secret"))], 1
        if case.startswith("tenant"):
            kind = "tenant-not-found" if case in ("tenant-selected", "tenant-unselected") else "tenant-required"
            refusal: dict[str, Any] = {
                "detail": {"code": "tenant_required" if case == "tenant-legacy" else "flag_off", "message": "denied"}
            }
            if case != "tenant-legacy":
                refusal["type"] = USER + kind
            look: Script = (
                []
                if case == "tenant-unselected"
                else [("/api/me", 200, {} if case == "tenant-lookup-bad" else WIRE["MeResponse"])]
            )
            return args, [(chunks, 403, refusal), *look], 1
        refusals: dict[str, tuple[int, Any]] = {
            "unknown": (401, {"type": USER + "future", "detail": {"code": "tenant_required", "message": "denied"}}),
            "auth": (401, {"type": USER + "authentication-required", "detail": {"code": "tenant_required"}}),
            "uncoded401": (401, {"detail": "denied"}),
            "uncoded403": (403, {}),
            "project": (
                409,
                {
                    "type": USER + "project-required",
                    "detail": {"projects": [{"project_id": "p", "slug": "slug", "name": "demo"}]},
                },
            ),
            "flag": (403, {"detail": {"code": "flag_off", "message": "disabled"}}),
            "validation": (422, {"detail": [{"loc": ["query", "id"], "msg": "bad"}]}),
            "redirect": (302, {"detail": "moved"}),
        }
        if case in refusals:
            return args, [(chunks, *refusals[case])], 1
        return args, calls, 0
    args = ["start"]
    if case == "usage":
        return [*args, "--bogus"], [], 2
    if case == "conflict":
        return [*args, "--dir", ".", "--runner-url", base], [], 2
    if case == "transport":
        return args, [], 1
    if case == "socket":
        args += ["--dir", "."]
    if case == "url-explicit":
        args += ["--runner-url", base]
    if case == "actor":
        args += ["--by", "old", "--by", "the operator", "--runner", "local"]
    if case == "by-id":
        args += ["--runner", "r1"]
    if case == "missing":
        args += ["--runner", "unknown"]
    if case == "ambiguous":
        args += ["--runner", "local"]
    items = [HOST]
    if case == "empty":
        items = []
    if case in ("multiple", "ambiguous"):
        items.append(dict(HOST, runner_id="r2", served=False, state="halted"))
    if case in ("starting", "halted"):
        items = [dict(HOST, served=False, state=case, halted_reasons=["bad config"])]
    listing = {"items": items}
    discover = ("/api/host/runners", 200, listing)
    if case in ("discover-invalid", "discover-typed"):
        return args, [(discover[0], 200, b"bad-secret" if case == "discover-invalid" else {"items": "bad-secret"})], 1
    if case in ("empty", "multiple", "ambiguous", "missing", "starting", "halted"):
        return args, [discover], 1
    answer = RELEASE
    if case in ("hub-pause", "null-id"):
        answer = dict(RELEASE, hub_paused=True, paused=True, runner_id=None if case == "null-id" else "r1")
    bad: dict[str, tuple[int, Any]] = {
        "error-trace": (403, {"type": USER + "flag-off", "detail": "disabled"}),
        "lost": (0, None),
        "typed": (200, dict(RELEASE, hub_paused="bad-secret")),
        "invalid": (200, b"bad-secret"),
        "refusal": (403, {"type": USER + "flag-off", "detail": "disabled"}),
    }
    return args, [discover, ("/runners/r1/api/runner", *bad.get(case, (200, answer)))], int(case in bad)


class SocketPeer(socketserver.UnixStreamServer):
    pass


@contextmanager
def world(role: str, case: str, install: str | None, exchange: Exchange | None = None) -> Generator[World]:
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        events: list[Event] = []
        writes: list[Any] = []

        class Peer(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def respond(self) -> None:
                data = self.rfile.read(int(self.headers.get("content-length", 0)))
                event: Event = (
                    self.command,
                    self.path,
                    {
                        k.lower(): v
                        for k, v in self.headers.items()
                        if k.lower()
                        not in {"host", "accept", "user-agent", "accept-encoding", "connection", "content-length"}
                    },
                    json.loads(data) if data else None,
                )
                events.append(event)
                if self.command == "POST" and self.path == "/v1/traces":
                    status, payload = 200, {}
                elif len(events) > len(script):
                    status, payload = 500, {}
                else:
                    _, status, payload = script[len(events) - 1]
                if self.command == "PATCH" and status in (0, 200):
                    writes.append(event[3])
                if not status:
                    return
                self.send_response(status)
                if status == 302:
                    self.send_header("Location", "/unexpected")
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(payload if isinstance(payload, bytes) else json.dumps(payload).encode())

            do_GET = do_PATCH = do_POST = respond

        uds = case in ("socket", "dir-env")
        server = SocketPeer(str(home / "host.sock"), Peer) if uds else HTTPServer(("127.0.0.1", 0), Peer)
        with server:
            base = "http://127.0.0.1:" + str(server.server_port if isinstance(server, HTTPServer) else 1)
            if exchange is None:
                args, script, code = plan(role, case, base)
            else:
                args = [*case.split(), *exchange.args]
                script: Script = []
                prefix = ""
                if role == "runner":
                    script.append(("/api/host/runners", 200, {"items": [HOST]}))
                    prefix = "/runners/r1"
                script.append((prefix + exchange.path, exchange.status, exchange.response))
                code = int(exchange.status >= 400)
            env = {
                "HOME": tmp,
                "XDG_CONFIG_HOME": tmp,
                "XDG_CACHE_HOME": str(home / "cache"),
                "XDG_DATA_HOME": str(home / "data"),
                "LANG": "C.UTF-8",
                "PATH": "/usr/bin:/bin",
                "WINTER_OFFLINE": "1",
                "BZ_HUB_URL": base,
                "BZ_RUNNER_URL": base,
                "BZ_HUB_TENANT": "" if case == "tenant-unselected" else "ambient",
                "BLIZZARD_LEASE_TOKEN": "forbidden",
            }
            if case in ("dir-env", "url-explicit"):
                env["BZ_RUNNER_DIR"] = "."
            if case == "suppressed":
                env.update(OTEL_EXPORTER_OTLP_ENDPOINT=base, BLIZZARD_TRACEPARENT="not-a-parent")
            if case in ("trace", "error-trace"):
                env.update(OTEL_EXPORTER_OTLP_ENDPOINT=base, OTEL_EXPORTER_OTLP_HEADERS="x-test=tr%61ce")
            config = home / "Library/Application Support" if sys.platform == "darwin" else home
            session = config / "blizzard/sessions.json"
            session.parent.mkdir(parents=True)
            session.write_text(
                json.dumps({"http://other": "never", base + "/": "synthetic" if case != "no-session" else 42})
            )
            if install:
                (home / "cache").symlink_to(install)
                (home / ".winterrc").write_text(f'[versions]\n{role}="{VERSION}"\n')

            def snapshot() -> list[tuple[Path, int, bytes | None]]:
                return [
                    (p.relative_to(home), p.stat().st_mode, p.read_bytes() if p.is_file() else None)
                    for p in sorted(home.rglob("*"))
                ]

            before = snapshot()
            thread = None
            if case == "transport":
                server.server_close()
            else:
                thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
                thread.start()
            try:
                result = subprocess.run(
                    [LAUNCHER if install else REFERENCE, role, *args],
                    input=b"",
                    capture_output=True,
                    cwd=tmp,
                    env=env,
                    timeout=22,
                )
            finally:
                if thread is not None:
                    server.shutdown()
                    thread.join()
            assert before == snapshot(), "unexpected file changes"
            yield result, base, events, writes, script, code


def check(role: str, case: str, install: str | None) -> tuple[str, str, Any]:
    leaf = "status" if role == "hub" else "start"
    branch = ledger(role)[leaf]["branches"][case]
    bindings = json.loads((ROOT / f"projects/{role}-cli/bindings.json").read_text())["adapters"]
    assert branch["authority"] == ("Hub" if role == "hub" else "SelectedRunner")
    assert branch["output"] == ("json" if case == "json" else "text")
    with world(role, case, install) as (proc, base, events, writes, script, code):
        err = comparable(proc.stderr.decode(), proc.returncode, native=bool(install))
        out = proc.stdout.decode()
        assert proc.returncode == code, (proc.returncode, err)
        assert not (err if code == 0 else out), (out, err)
        assert "bad-secret" not in err and "synthetic" not in err and "Traceback" not in err
        parent = None
        if case in ("trace", "error-trace"):
            method, path, headers, body = events.pop()
            assert (method, path, headers) == (
                "POST",
                "/v1/traces",
                {"content-type": "application/json", "x-test": "trace"},
            ), (method, path, headers)
            resource = body["resourceSpans"][0]
            scope = resource["scopeSpans"][0]
            span = scope["spans"][0]
            assert span["attributes"][-1]["value"] == {"intValue": str(code)}
            if code:
                assert span["status"] == {"code": 2}
            assert scope["scope"] == {"name": "blizzard.cli", "version": "1"}
            parent = f"00-{span.pop('traceId')}-{span.pop('spanId')}-01"
            assert re.fullmatch("00-[0-9a-f]{32}-[0-9a-f]{16}-01", parent)
            assert 0 < int(span.pop("startTimeUnixNano")) <= int(span.pop("endTimeUnixNano"))
            assert span["name"] == ("hub status" if role == "hub" else "runner start") and span["kind"] == 1, span
        else:
            body = None
        assert branch["effects"] == (["trace"] if parent else []) + (["local-resume"] if writes else []), (
            role,
            case,
            "effects",
        )
        for call, event in zip(branch["calls"], events, strict=True):
            method, path, _, _ = bindings[call]
            assert (method, path.replace("{runner_id}", "r1")) == (event[0], event[1].split("?")[0]), (role, case, call)
        assert len(events) == len(script), (len(events), len(script), err)
        for event, (path, _status, _) in zip(events, script, strict=True):
            patch = path.startswith("/runners/")
            headers: dict[str, str] = {}
            if parent:
                headers["traceparent"] = parent
            if role == "hub":
                if case != "no-session":
                    headers["authorization"] = "Bearer synthetic"
                if path != "/api/me" and case != "tenant-unselected":
                    headers["x-winter-tenant"] = "selected" if case in ("json", "text", "trace", "late") else "ambient"
            if patch:
                headers["content-type"] = "application/json"
            expected = (
                "PATCH" if patch else "GET",
                path,
                headers,
                {"paused": False, "by": "the operator" if case == "actor" else "operator"} if patch else None,
            )
            assert json.dumps(event, sort_keys=True) == json.dumps(expected, sort_keys=True), (
                event[:2],
                expected[:2],
                list(event[2]),
                list(headers),
            )
        assert len(writes) == sum(path.startswith("/runners/") and status in (200, 0) for path, status, _ in script)
        if case in ("invalid", "typed", "discover-invalid", "discover-typed"):
            assert err.count("\n") == 1 and f"unreadable answer from the {role} at {base}" in err, err
            assert re.match(r"Error: (GET|PATCH|POST) /\S+: unreadable", err), err
        if case == "json":
            assert [c["chunk_id"] for c in json.loads(out)["chunks"]] == ["sample", "second"] and "\\u2603" in out
        if case in ("uncoded401", "uncoded403"):
            expected = {
                "uncoded401": ("not authenticated — run `blizzard hub login`", "denied"),
                "uncoded403": ("forbidden", "GET /chunks: HTTP 403"),
            }[case]
            assert err == "Error: " + expected[int(bool(install))] + "\n", err
            err = ""
        if case in ("transport", "lost"):
            if install:
                assert (
                    err
                    == f"Error: {'start' if role == 'runner' else 'GET /chunks'}: could not reach the {role} at {base}\n"
                ), err
            else:
                assert ("refused" if case == "transport" else "disconnected") in err.lower(), err
            err = ""
        if case in ("hub-pause", "null-id"):
            out = out.replace("`blizzard hub runner ", "`winter hub runner ")
        if case == "auth":
            err = err.replace("`blizzard hub login`", "`winter hub login`")
        # The native client puts a refusal's next step on its own tip line; the Python one joins it with a dash.
        err = err.replace("\ntip: ", " — ")
        return out, err.replace(base, "<peer>"), body


def check_exchange(role: str, path: str, exchange: Exchange, install: str | None) -> tuple[bytes, bytes]:
    with world(role, path, install, exchange) as (proc, base, events, writes, script, code):
        headers: dict[str, str] = {}
        expected: list[Event] = []
        if role == "runner":
            expected.append(("GET", "/api/host/runners", {}, None))
        else:
            headers["authorization"] = "Bearer synthetic"
            if not path.startswith("admin "):
                headers["x-winter-tenant"] = "ambient"
        if exchange.door:
            headers["x-winter-door"] = "cli"
        if exchange.body is not None:
            headers["content-type"] = "application/json"
        expected.append((exchange.method, script[-1][0], headers, exchange.body))
        assert events == expected, (role, path, events, expected, proc.stderr)
        assert writes == ([exchange.body] if exchange.method == "PATCH" else []), path
        assert proc.returncode == code, (role, path, proc.returncode, proc.stderr)
        assert not (proc.stdout if code else proc.stderr), (path, proc.stdout, proc.stderr)
        err = comparable(proc.stderr.replace(base.encode(), b"<peer>"), proc.returncode, native=bool(install))
        if path == "chunk pm":
            err = err.replace(b"`blizzard hub chunk ", b"`winter hub chunk ")
            assert err.startswith(b"warning: `winter hub chunk pm` is deprecated"), err
        if code:
            assert b"Error: " in err and b"disabled" in err, (path, err)
        elif "--json" in exchange.args:
            assert json.loads(proc.stdout) == exchange.response, (path, proc.stdout)
        else:
            assert proc.stdout.strip(), path
        assert b"synthetic" not in proc.stdout + proc.stderr and b"Traceback" not in proc.stderr
        return proc.stdout, err


def compare_exchanges(role: str, cache: str, cases: list[str]) -> None:
    saved = ledger(role)
    executed: dict[str, list[str]] = {}
    covered = {"status" if role == "hub" else "start": f"{len(cases)} foundation cases"}
    for exchange in exchanges(role):
        row = saved[exchange.command]
        assert row["state"] == "implemented"
        for path in spellings(exchange.command, row):
            print(role, path, exchange.method, exchange.status, flush=True)
            reference = check_exchange(role, path, exchange, None)
            candidate = check_exchange(role, path, exchange, cache)
            assert candidate == reference, (role, path, reference, candidate)
            covered[path] = f"{exchange.method} {exchange.status} only"
        mode = "json" if "--json" in exchange.args else "text"
        executed.setdefault(exchange.command, []).append(f"{exchange.method} {exchange.path} {exchange.status} {mode}")
    planned = {k: r["evidence"]["launcher"] for k, r in saved.items() if "launcher" in r.get("evidence", {})}
    assert executed == planned, (executed, planned)
    print(f"{role}: {len(covered)} spellings in launcher comparisons; see refusals.py for direct CLI comparisons")


def main() -> None:
    if not __debug__:
        raise RuntimeError("assertions required")
    for role in sys.argv[2:]:
        cases = HUB if role == "hub" else RUNNER
        reconcile(role, cases)
        with tempfile.TemporaryDirectory() as cache:
            subprocess.run(
                [ROOT / "scripts/fleet-cli-package", role], env=dict(os.environ, XDG_CACHE_HOME=cache), check=True
            )
            for case in cases:
                print(role, case, flush=True)
                reference = check(role, case, None)
                candidate = check(role, case, cache)
                for field, a, b in zip(("stdout", "stderr", "trace"), reference, candidate, strict=True):
                    assert a == b, (role, case, field, a, b)
            compare_exchanges(role, cache, cases)


if __name__ == "__main__":
    main()
