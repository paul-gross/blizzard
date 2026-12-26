"""Compare actual requests and CLI results when an isolated daemon refuses an operation."""

import json
import os
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from socketserver import UnixStreamServer
from typing import Any
from unittest.mock import patch
from urllib.parse import parse_qsl, urlsplit

from click.testing import CliRunner
from compare import HOST, ROOT
from inventory import NATIVE_ONLY, PROJECT_LOOKUP, blizzard, ledger, spellings, unique
from native import comparable
from operator_commands import CONFIG
from reference import silence

EXTRA = {
    "credential check": "--repo sample",
    "chunk set": "--default-model example",
    "chunk migrate": "--to-graph sample",
    "project base": "--inherit",
    "project check edit": "--command example",
    "repo check edit": "--command example",
    "project link": "--source sample",
    "project unlink": "--source sample",
    "item edit": "--title example",
    "garden-proposal edit": "--title example",
    "cadence chore edit": "--note example",
    "workspace edit": "max_environments=2",
    "subscription edit": 'name="demo"',
    "subscription create": 'name="demo" provider="claude"',
    "artifact get": "example",
    "clear-floor": "--runner r1",
    "forge create": "--attempt-timeout 12.5 --retry-delays 2,5",
    "forge edit": "--retry-delays none --clear attempt-timeout",
}

# Optional options no spelling passes: (command, arguments added to its required ones, whether it reaches the hub).
OPTIONAL = [
    ("repo create", "--no-ci-grace 30", True),
    ("repo create", "--no-ci-grace 4.5", False),
    ("repo edit", "--no-ci-grace 30", True),
    ("repo edit", "--no-ci-grace 4.5", False),
    ("repo edit", "--clear no-ci-grace", True),
    ("repo edit", "--no-ci-grace 30 --clear no-ci-grace", False),
]


def arguments(role: str, key: str, meta: dict[str, Any]) -> list[str]:
    args: list[str] = []
    values = dict(
        since="2025-01-01",
        until="2025-01-02",
        to="2025-01-01",
        path="-",
        file="input.yaml",
        value="true",
        token="hub:example",
        email="u@example.org",
        runner="r1",
        prerequisite_chunk_id="second",
        merge_ids="second",
        **{"body-file": "input.yaml", "api-base": "https://example.invalid"},
    )
    values["introduced-boundary"] = "2025-01-01"
    if role == "hub" and key.startswith("settings "):
        values["key"] = "default_urgency"
    if role == "runner":
        values["file"] = "input.toml"
        values["name"] = "winter"
    for p in meta["params"]:
        name = p["key"]
        if not p.get("required"):
            if name in ("front", "first", "yes") or (key.endswith(" edit") and name == "name"):
                args.append("--" + name)
                if name == "name":
                    args.append("example")
            continue
        if not p.get("argument"):
            args.append("--" + name)
        if not p.get("flag"):
            args.append(p["choices"][0] if p.get("choices") else values.get(name, "sample"))
    return args + EXTRA.get(key, "").split()


def run(home: str, server: HTTPServer) -> None:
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
    problems: list[str] = []
    checked = 0
    runner = CliRunner()
    with (
        patch.dict(os.environ, env, clear=True),
        runner.isolated_filesystem(temp_dir=home),
        UnixStreamServer("host.sock", Peer) as uds,
    ):
        threading.Thread(target=uds.serve_forever, daemon=True).start()
        Path("winter-host.toml").write_text(CONFIG)
        Path("data").mkdir()
        Path("data/host.db").touch()
        Path("input.yaml").write_text("{}\n")
        Path("input.toml").write_text("agents = 1\n")
        check_tracing(env, base)
        for role in ["hub", "runner"]:
            saved = ledger(role)
            catalog = json.loads((ROOT / f"projects/{role}-cli/commands.json").read_text())["commands"]
            for key, meta in catalog.items():
                if key in ("login", "logout") or key in NATIVE_ONLY[role]:
                    continue
                args = arguments(role, key, meta)
                events.clear()
                result = runner.invoke(blizzard, [role, *key.split(), *args], input="example\n")
                error = result.stderr_bytes
                if (role, key) == ("hub", "settings unset"):
                    usage, help_line, rest = error.split(b"\n", 2)
                    usage = usage.replace(b"Usage: blizzard hub ", b"Usage: winter hub ")
                    help_line = help_line.replace(b"Try 'blizzard hub ", b"Try 'winter hub ")
                    error = b"\n".join((usage, help_line, rest))
                if key in ("chunk pm", "pm-items", "attach"):
                    warning, separator, rest = error.partition(b"\n")
                    assert warning.startswith(b"warning: `blizzard ")
                    error = warning.replace(b"`blizzard ", b"`winter ") + separator + rest
                expected = (
                    events.copy(),
                    result.exit_code,
                    result.stdout_bytes,
                    comparable(error, result.exit_code, False),
                )
                observed = [f"{method} {path}" for method, path, *_ in events]
                assert observed == saved[key]["evidence"]["peer"], (role, key, observed)
                if (role, key) == ("hub", "runner enroll"):
                    # The current Python CLI goes straight to issuance. Rust
                    # stops at its mandatory registration read on refusal.
                    ((_, _, query, headers, body),) = expected[0]
                    expected[0][:] = [("GET", "/api/runners/sample", query, headers, body)]
                if role == "hub" and key in PROJECT_LOOKUP:
                    # Rust stops at its read of the tenant's projects on refusal.
                    ((_, _, query, headers, _),) = expected[0]
                    read = {k: v for k, v in headers.items() if k not in ("content-type", "x-winter-door")}
                    expected[0][:] = [("GET", "/api/projects", query, read, b"")]
                for path in spellings(key, {"aliases": meta.get("aliases", [])}):
                    events.clear()
                    proc = subprocess.run(
                        [ROOT / f"target/debug/winter-{role}", *path.split(), *args],
                        env=dict(env, WINTER_INVOKED_AS="winter " + role),
                        capture_output=True,
                        input=b"example\n",
                        timeout=10,
                    )
                    actual = events.copy(), proc.returncode, proc.stdout, comparable(proc.stderr, proc.returncode, True)
                    checked += 1
                    # The sampled key, default_urgency, has no default to restore.
                    local = (role, key) == ("hub", "settings unset")
                    if bool(expected[0]) == local or expected != actual:
                        print(role, path, expected, actual, flush=True)
                        problems.append(path)
        problems += check_optional(env, runner)
        uds.shutdown()
    assert not problems, problems
    assert checked == 325, checked
    print(f"{checked} command spellings matched Python on refusal or local validation")


events: list[tuple[str, str, list[tuple[str, str]], dict[str, str], Any]] = []


def check_optional(env: dict[str, str], runner: CliRunner) -> list[str]:
    catalog = json.loads((ROOT / "projects/hub-cli/commands.json").read_text())["commands"]
    problems: list[str] = []
    for key, extra, sends in OPTIONAL:
        args = [*key.split(), *arguments("hub", key, catalog[key]), *extra.split()]
        events.clear()
        result = runner.invoke(blizzard, ["hub", *args], input="example\n")
        error = result.stderr_bytes.replace(b"Usage: blizzard hub ", b"Usage: winter hub ")
        error = error.replace(b"Try 'blizzard hub ", b"Try 'winter hub ")
        expected = events.copy(), result.exit_code, result.stdout_bytes, comparable(error, result.exit_code, False)
        events.clear()
        proc = subprocess.run(
            [ROOT / "target/debug/winter-hub", *args],
            env=dict(env, WINTER_INVOKED_AS="winter hub"),
            capture_output=True,
            input=b"example\n",
            timeout=10,
        )
        actual = events.copy(), proc.returncode, proc.stdout, comparable(proc.stderr, proc.returncode, True)
        if bool(expected[0]) != sends or expected != actual:
            print(key, extra, expected, actual, flush=True)
            problems.append(f"{key} {extra}")
    return problems


def check_tracing(env: dict[str, str], base: str) -> None:
    operator = {k: v for k, v in env.items() if not k.startswith("BLIZZARD_")}
    operator["OTEL_EXPORTER_OTLP_ENDPOINT"] = base
    operator["OTEL_EXPORTER_OTLP_HEADERS"] = "x-test=hello%20world"
    for extra in ({}, {"OTEL_SDK_DISABLED": " TRUE "}, {"OTEL_TRACES_EXPORTER": " None "}):
        events.clear()
        p = subprocess.run(
            [ROOT / "target/debug/winter-hub", "status", "--bogus"],
            env=operator | extra,
            capture_output=True,
            timeout=5,
        )
        assert p.returncode == 2 and not p.stdout
        if extra:
            assert not events
            continue
        (event,) = events
        assert event[:2] == ("POST", "/v1/traces") and event[3]["x-test"] == "hello world"
        span = event[4]["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
        assert span["name"] == "hub status" and span["status"]["code"] == 2
    events.clear()
    parent = "00-" + "a" * 32 + "-" + "b" * 16 + "-01"
    p = subprocess.run(
        [ROOT / "target/debug/winter-runner", "chunk", "notes"],
        env=dict(env, BLIZZARD_TRACEPARENT=parent),
        capture_output=True,
        timeout=5,
    )
    assert p.returncode == 1
    request, trace = events
    assert trace[:2] == ("POST", "/runners/r1/v1/traces") and trace[3]["x-winter-lease-token"] == "synthetic"
    span = trace[4]["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
    assert span["traceId"] == "a" * 32 and span["parentSpanId"] == "b" * 16
    assert request[3]["traceparent"] == f"00-{span['traceId']}-{span['spanId']}-01"
    for command in ("heartbeat", "session-end"):
        p = subprocess.run(
            [ROOT / "target/debug/winter-runner", command],
            env=dict(env, BLIZZARD_RUNNER_URL="invalid"),
            capture_output=True,
            timeout=5,
        )
        assert p.returncode == 0 and b"skipping" in p.stderr


class Peer(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        pass

    def handle_request(self) -> None:
        data = self.rfile.read(int(self.headers.get("content-length", 0)))
        uri = urlsplit(self.path)
        headers = {
            k.lower(): v
            for k, v in self.headers.items()
            if k.lower().startswith("x-") or k.lower() in ("authorization", "if-match", "content-type", "traceparent")
        }
        body: Any = data
        if data and "json" in self.headers.get("content-type", ""):
            body = json.loads(data, object_pairs_hook=unique)
            if not uri.path.endswith("/v1/traces"):
                body = json.dumps(body, sort_keys=True)
        events.append(
            (
                self.command,
                uri.path,
                parse_qsl(uri.query, keep_blank_values=True),
                headers,
                body,
            )
        )
        discover = uri.path == "/api/host/runners"
        self.send_response(200 if discover or uri.path == "/api/health" else 403)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(
            json.dumps(
                {"items": [HOST]} if discover else {"type": "urn:blizzard:problem:flag-off", "detail": "disabled"}
            ).encode()
        )

    do_GET = do_PATCH = do_PUT = do_DELETE = do_POST = handle_request


if __name__ == "__main__":
    silence()
    with tempfile.TemporaryDirectory() as home, HTTPServer(("127.0.0.1", 0), Peer) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            run(home, server)
        finally:
            server.shutdown()
