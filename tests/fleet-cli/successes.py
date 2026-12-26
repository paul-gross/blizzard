"""Replay pinned successful command/mode scripts against Python and Rust using only private peers."""

import json
import os
import re
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from socketserver import UnixStreamServer
from typing import Any
from unittest.mock import patch
from urllib.parse import urlsplit

from click.testing import CliRunner
from compare import HOST, WIRE
from inventory import HERE, NATIVE_ONLY, PROJECT_LOOKUP, ROOT, blizzard, unique
from operator_commands import CONFIG
from reference import silence
from refusals import arguments

type Reply = tuple[int, Any]
type Event = tuple[str, str, str, list[tuple[str, str]], str | bytes]
SCRIPTS: dict[str, list[str]] = json.loads((HERE / "successes.json").read_text(), object_pairs_hook=unique)
STAMP = "2025-01-01T00:00:00Z"
ENDPOINT = "https://example.invalid"

# Only the command references on these exact lines change executable. In
# particular, the following line of a token instruction is opaque service data.
TOKEN_HINT = "bearer token, shown only once — on the runner's host, pipe it on stdin to `winter runner token set --runner sample`:"
START_HINT = "note: runner sample also paused itself — clear that with `{exe} runner start`"
PM_WARNING = "warning: `{exe} hub chunk pm` is deprecated — use `{exe} hub chunk work-items`"
STDOUT_HINTS = {
    "hub routine run": "not yet claimable — promote it with: {exe} hub chunk promote sample",
    "hub runner add": TOKEN_HINT,
    "hub runner enroll": TOKEN_HINT,
    "hub runner pause": START_HINT,
    "hub runner resume": START_HINT,
}
STDERR_WARNINGS = {
    "hub chunk pm": PM_WARNING,
    "hub chunk pm --json": PM_WARNING,
    "runner attach": "warning: `{exe} runner attach` is deprecated — use `{exe} runner artifact create`",
    "runner pm-items": "warning: `{exe} runner pm-items` is deprecated — use `{exe} runner work-items`",
}
ENROLL_PREFLIGHT = {
    "hub runner enroll": "hub runner get",
    "hub runner enroll --json": "hub runner get --json",
}


def command_line(case: str, data: bytes, templates: dict[str, str], index: int) -> bytes:
    if case not in templates:
        return data
    lines = data.split(b"\n")
    template = templates[case]
    assert len(lines) > index and lines[index] == template.format(exe="blizzard").encode(), (case, index)
    lines[index] = template.format(exe="winter").encode()
    return b"\n".join(lines)


# Nullable fields that must be populated together for these scenarios. A half-day window
# exercises two replay requests (including the boundary) for the single day in arguments().
EXAMPLES: dict[str, dict[str, Any]] = {
    "HostSubscriptionView": {"revision": 2},
    "HostWorkspaceView": {"revision": 2},
    "TraceStatusResponse": {"endpoint": ENDPOINT, "replay_max_window_seconds": 43200},
    "RunnerTraceStatusResponse": {"endpoint": ENDPOINT, "replay_max_window_seconds": 43200},
    "EgressStatusResponse": {
        "directory": "data/export",
        "format": "parquet",
        "min_free_bytes": 1024,
        "free_bytes": 4096,
    },
    "TenantDeletionResponse": {"rows_removed": 2},
    "RunnerEnrollmentResponse": {"runner_id": "sample"},
    "RepositorySummary": {"no_ci_grace_seconds": 30},
    "SelfTestView": {"status": "passed"},
    "WorkSourceSummary": {
        "work_source_id": "sample",
        "slug": "sample",
        "revision": 2,
        "provider": "github",
        "locator": "user/project",
        "forge_slug": "sample",
        "created_by": "user",
        "created_at": STAMP,
        "held_for_seconds": 120,
        "timeout_seconds": 2.5,
    },
}


def sample(schema: dict[str, Any], schemas: dict[str, Any], field: str = "") -> Any:
    """Build nonempty examples from the response schema, retaining optional fields on the wire."""
    if "$ref" in schema:
        name = schema["$ref"].split("/")[-1]
        if name in WIRE:
            return WIRE[name]
        value = sample(schemas[name], schemas, field)
        if name in EXAMPLES:
            value.update(EXAMPLES[name])
        return value
    if "const" in schema:
        return schema["const"]
    if "enum" in schema:
        return schema["enum"][0]
    for union in ("anyOf", "oneOf"):
        if union in schema:
            if {"type": "null"} in schema[union]:
                return None
            return sample(schema[union][0], schemas, field)
    match schema.get("type"):
        case "array":
            return [sample(schema["items"], schemas, field)]
        case "object":
            return {k: sample(v, schemas, k) for k, v in schema.get("properties", {}).items()}
        case "boolean":
            return field in ("ok", "enabled", "won", "success", "valid", "reached", "recorded", "passed", "settled")
        case "integer":
            return 2
        case "number":
            return 1.25
        case "string":
            if schema.get("format") == "date-time" or field.endswith("_at"):
                return STAMP
            return {
                "email": "u@example.org",
                "runner_id": "r1",
                "title": "Review café",
                "description": "Example work",
                "url": ENDPOINT,
            }.get(field, "sample")
        case _:
            return {}


def responses(role: str, calls: set[str]) -> dict[str, Reply]:
    doc = json.loads((ROOT / f"openapi/{role}.openapi.json").read_text())
    replies: dict[str, Reply] = {}
    for path, verbs in doc["paths"].items():
        for method, op in verbs.items():
            route = method.upper() + " " + path
            pattern = re.compile(re.sub(r"\{[^}]+\}", "[^/]+", route))
            for call in calls:
                if (call in replies and call != route) or not pattern.fullmatch(call):
                    continue
                code, response = next((k, v) for k, v in op["responses"].items() if k.startswith("2"))
                schema = response.get("content", {}).get("application/json", {}).get("schema", {})
                replies[call] = int(code), sample(schema, doc["components"]["schemas"])
    assert calls == replies.keys(), calls - replies.keys()
    if role == "runner":
        replies["GET /api/host/runners"] = 200, {"items": [HOST]}
        replies["POST /api/host/runners"] = 200, dict(HOST, runner_id="r2", name="winter")
        replies["GET /api/host/settings/export"] = 200, {"agents": 2}
    else:
        replies["GET /api/admin/settings/export"] = 200, {"sample": {"limit": 2}}
    return replies


events: list[Event] = []
script: list[tuple[str, Reply]] = []


class Peer(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        pass

    def handle_request(self) -> None:
        data = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        uri = urlsplit(self.path)
        headers = [
            (k.lower(), v)
            for k, v in self.headers.items()
            if k.lower().startswith("x-") or k.lower() in ("authorization", "if-match", "content-type", "traceparent")
        ]
        headers.sort(key=lambda pair: pair[0])
        call = f"{self.command} {uri.path}"
        # Only request JSON is structural. Canonical text distinguishes true from 1
        # and preserves array order; the encoded target retains every query pair.
        body: str | bytes = data
        if data and "json" in self.headers.get("content-type", ""):
            body = json.dumps(json.loads(data, object_pairs_hook=unique), sort_keys=True)
        peer = "socket" if isinstance(self.server, UnixStreamServer) else "tcp"
        events.append((call, peer, self.path, headers, body))
        status, reply = script.pop(0)[1] if script and script[0][0] == call else (500, {"detail": "unexpected call"})
        raw = b"" if status == 204 else json.dumps(reply).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    do_GET = do_POST = do_PATCH = do_DELETE = do_PUT = handle_request


def in_sole_project(calls: list[Event], replies: dict[str, Reply]) -> tuple[list[Event], list[tuple[str, Reply]]]:
    """The native client's calls for one the Python client sends without a project: a read of the tenant's projects,
    then the same call on the route of the only one."""
    ((call, peer, target, headers, body),) = calls
    listing = "GET /api/projects"
    status, projects = replies[listing]
    (project,) = projects["projects"]
    prefix = f"/api/projects/{project['project_id']}/"
    scoped = call.replace("/api/", prefix, 1)
    read = [(k, v) for k, v in headers if k not in ("content-type", "x-winter-door")]
    return (
        [
            (listing, peer, "/api/projects", read, b""),
            (scoped, peer, target.replace("/api/", prefix, 1), headers, body),
        ],
        [(listing, (status, projects)), (scoped, replies[call])],
    )


def compare(role: str, runner: CliRunner, env: dict[str, str]) -> list[str]:
    problems: list[str] = []
    catalog = json.loads((ROOT / f"projects/{role}-cli/commands.json").read_text())["commands"]
    cases = {k: v for k, v in SCRIPTS.items() if k.startswith(role + " ")}
    # Browser sessions and interactive takeover have their own effect-aware
    # suites. The sampled key of hub settings unset, default_urgency, is refused
    # locally; tests/fleet-cli/admin_commands.py unsets default_graph.
    separate = {"login", "logout", "settings unset"} if role == "hub" else {"takeover"}
    required: set[str] = set()
    for name, command in catalog.items():
        if name not in separate and name not in NATIVE_ONLY[role]:
            required.add(f"{role} {name}")
            if any(p["key"] == "json" for p in command["params"]):
                required.add(f"{role} {name} --json")
    assert required == cases.keys(), required ^ cases.keys()
    replies = responses(role, {call for calls in cases.values() for call in calls})
    looked_up = 0
    registrations: dict[str, Event] = {}
    # Run both get cases before enrollment so each preflight has its own reference request.
    for case in sorted(cases, key=lambda name: name in ENROLL_PREFLIGHT):
        calls = cases[case]
        key = case.removeprefix(role + " ").removesuffix(" --json")
        assert (role, key) != ("runner", "takeover")
        args = [*key.split(), *arguments(role, key, catalog[key])]
        if case.endswith(" --json"):
            args.append("--json")
        steps = [(call, replies[call]) for call in calls]
        script[:] = steps
        events.clear()
        result = runner.invoke(blizzard, [role, *args], input="example\n")
        assert result.exit_code == 0 and [e[0] for e in events] == calls, (
            case,
            result.exception,
            result.stderr,
            events,
            script,
        )
        expected_calls = events.copy()
        if case in ENROLL_PREFLIGHT.values():
            (registration,) = expected_calls
            assert registration[0] == "GET /api/runners/sample"
            registrations[case] = registration
        if case in ENROLL_PREFLIGHT:
            assert calls == ["POST /api/runners/sample/enrollments"]
            registration = registrations[ENROLL_PREFLIGHT[case]]
            expected_calls.insert(0, registration)
            steps.insert(0, (registration[0], replies[registration[0]]))
        if role == "hub" and key in PROJECT_LOOKUP:
            expected_calls, steps = in_sole_project(expected_calls, replies)
            looked_up += 1
        expected = (
            expected_calls,
            0,
            command_line(case, result.stdout_bytes, STDOUT_HINTS, 1),
            command_line(case, result.stderr_bytes, STDERR_WARNINGS, 0),
        )
        prompt = Path("workspace-prompt.md")
        installed = (prompt.read_bytes(), prompt.stat().st_mode) if case == "runner prompt install" else None
        if installed is not None:
            prompt.unlink()  # Give Rust the same empty destination inside the isolated filesystem.
        script[:] = steps
        events.clear()
        proc = subprocess.run(
            [ROOT / f"target/debug/winter-{role}", *args],
            env=dict(env, WINTER_INVOKED_AS="winter " + role),
            capture_output=True,
            input=b"example\n",
            timeout=10,
        )
        actual = events.copy(), proc.returncode, proc.stdout, proc.stderr
        if installed is not None:
            assert (prompt.read_bytes(), prompt.stat().st_mode) == installed, case
        if actual != expected:
            problems.append(case)
            for label, want, got in zip(("calls", "exit", "stdout", "stderr"), expected, actual, strict=True):
                if want != got:
                    if isinstance(want, bytes) and isinstance(got, bytes):
                        common = min(len(want), len(got))
                        offset = next((i for i in range(common) if want[i] != got[i]), common)
                        print(
                            case, label, "first difference at byte", offset, "lengths", len(want), len(got), flush=True
                        )
                    else:
                        print(case, label, "expected", repr(want), "got", repr(got), flush=True)
                    break
    assert looked_up == (2 * len(PROJECT_LOOKUP) if role == "hub" else 0), looked_up
    return problems


def run(home: str, server: HTTPServer) -> None:
    assert STDOUT_HINTS.keys() | STDERR_WARNINGS.keys() | ENROLL_PREFLIGHT.keys() <= SCRIPTS.keys()
    base = f"http://127.0.0.1:{server.server_port}"
    env = {
        "HOME": home,
        "XDG_CONFIG_HOME": home,
        "PATH": "/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "BZ_HUB_URL": base,
        "BZ_RUNNER_URL": base,
        "BZ_HUB_TENANT": "ambient",
        "BLIZZARD_RUNNER_URL": base + "/runners/r1",
        "BLIZZARD_LEASE_TOKEN": "synthetic",
        "BLIZZARD_LEASE_ID": "lease",
        "BZ_HOST_TOKEN": "synthetic",
    }
    runner = CliRunner()
    with (
        patch.dict(os.environ, env, clear=True),
        runner.isolated_filesystem(temp_dir=home),
        UnixStreamServer("host.sock", Peer) as uds,
    ):
        Path("winter-host.toml").write_text(CONFIG.replace("http://hub.invalid", base))
        Path("data").mkdir()
        Path("data/host.db").touch()
        Path("input.yaml").write_text("{}\n")
        Path("input.toml").write_text("agents = 1\n")
        threading.Thread(target=uds.serve_forever, daemon=True).start()
        try:
            problems = compare("hub", runner, env) + compare("runner", runner, env)
        finally:
            uds.shutdown()
    assert not problems, problems
    assert len(SCRIPTS) == 467, len(SCRIPTS)
    print(f"{len(SCRIPTS)} successful command/mode scripts matched Python")


if __name__ == "__main__":
    silence()
    with tempfile.TemporaryDirectory() as home, HTTPServer(("127.0.0.1", 0), Peer) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            run(home, server)
        finally:
            server.shutdown()
