#!/usr/bin/env python3
"""Exercise winter-runner against disposable HTTP peers. Pass --reference to compare blizzard."""

import json
import socketserver
import subprocess
import sys
import tempfile
import threading
from collections.abc import Sequence
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import ClassVar

from native import comparable

Call = tuple[str, str, object, str | None, str | None]
Result = tuple[int, str, str, list[Call]]
Step = (
    tuple[str, str, object]
    | tuple[str, str, object, int]
    | tuple[str, str, object, int, object]
    | tuple[str, str, object, int, object, str]
)

ROOT = Path(__file__).resolve().parents[2]
RUNNER: dict[str, object] = {
    "name": "lake",
    "runner_id": "r1",
    "state": "serving",
    "served": True,
    "bindings": [],
    "halted_reasons": [],
    "agents_in_use": 0,
    "max_agents": 2,
    "pause": None,
    "start_failure": None,
    "throttle": None,
}
WORKSPACE: dict[str, object] = {
    "workspace_id": "w1",
    "state": "active",
    "max_environments": 2,
    "revision": 4,
    "settings": {},
}
SETTINGS: dict[str, object] = {
    "revision": 4,
    "settings": [],
    "settings_error": None,
    "in_force": {"revision": None, "since": None, "failed": None},
}
STATUS: dict[str, object] = {
    "runner_name": "lake",
    "runner_id": "r1",
    "workspace_id": "w1",
    "tenant_id": None,
    "tenant_name": None,
    "identity": None,
    "last_tick_at": None,
    "throttle": None,
    "gates": [],
    "unenforceable_gates": None,
    "routing_conflicts": [],
    "served_projects": None,
    "unmatched_bindings": [],
    "capacities": {"agents": 2, "used": 0, "free": 2, "bindings": []},
    "pause": {"local": False, "hub": False, "effective": False, "local_reason": None},
    "hub": {
        "endpoint": "http://hub.invalid",
        "reachable": False,
        "last_contact_at": None,
        "buffer_depth": 0,
        "hub_version": None,
        "window": None,
    },
}
HOST = "/api/host"
API = "/runners/r1/api"
HEALTH: Step = ("GET", "/api/health", {})
LIST = ("GET", HOST + "/runners", {"items": [RUNNER]})
SPACES = ("GET", HOST + "/workspaces", {"items": [WORKSPACE, dict(WORKSPACE, workspace_id="w2")]})
EMPTY: dict[str, object] = {"items": []}
CONFIG = """hub_url = "http://hub.invalid"
[[runner]]
id = "r1"
name = "lake"
agents = 2
projects = [{project = "p1", workspace = "w2"}]
"""


class Peer(BaseHTTPRequestHandler):
    calls: ClassVar[list[Call]] = []
    replies: ClassVar[dict[tuple[str, str], tuple[object, int]]] = {}

    def handle_request(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.calls.append(
            (
                self.command,
                self.path,
                json.loads(body) if body else None,
                self.headers.get("If-Match"),
                self.headers.get("Authorization"),
            )
        )
        reply, status = self.replies.get((self.command, self.path), (None, 500))
        data = json.dumps(reply).encode() if status != 204 else b""
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if data:
            self.wfile.write(data)

    do_GET = do_PATCH = do_POST = do_DELETE = do_PUT = handle_request

    def log_message(self, format: str, *args: object) -> None:
        pass


def check(home: Path, port: int) -> None:
    def run(
        args: list[str],
        steps: Sequence[Step],
        *,
        local: bool = False,
        code: int = 0,
        stdin: str = "",
        token: bool = True,
        compare: bool = True,
    ) -> tuple[str, str]:
        env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8"}
        if token:
            env["BZ_HOST_TOKEN"] = "dummy-host"
        if not local:
            args = [*args, "--runner-url", f"http://127.0.0.1:{port}"]
        Peer.replies = {}
        expected: list[Call] = []
        for step in steps:
            Peer.replies[step[:2]] = (step[2], 200 if len(step) == 3 else step[3])
            body = step[4] if len(step) == 5 or len(step) == 6 else None
            revision = step[5] if len(step) == 6 else None
            expected.append((step[0], step[1], body, revision, None))

        def invoke(*cmd: str | Path) -> Result:
            Peer.calls = []
            p = subprocess.run(
                [*cmd, *args], cwd=home, env=env, timeout=12, text=True, input=stdin, capture_output=True
            )
            return p.returncode, p.stdout, p.stderr, Peer.calls

        result = invoke(ROOT / "target/debug/winter-runner")
        if compare and "--reference" in sys.argv:
            reference = invoke(ROOT / "tests/fleet-cli/reference", "runner")

            def normalize(r: Result, native: bool) -> tuple[int, object, str, list[Call]]:
                rc, out, err, calls = r
                if out.startswith("{"):
                    out = json.loads(out)
                return rc, out, comparable(err, rc, native), calls

            assert normalize(result, True) == normalize(reference, False), (args, result, reference)
        assert result[0] == code and result[3] == expected, (args, result, expected)
        return result[1], result[2]

    (home / "winter-host.toml").write_text(CONFIG)
    (home / "data").mkdir()
    (home / "data/host.db").touch()
    take = API + "/chunks/c1/takeovers"
    disabled = {"type": "urn:blizzard:problem:flag-off", "detail": "disabled"}
    for command, method, path, request in [
        ("takeover c1", "POST", take, {"force": False}),
        ("requeue c1", "POST", API + "/chunks/c1/requeues", None),
        ("selftest demo", "POST", API + "/selftests", {"harness": "demo"}),
        ("transcript get c1 s1", "GET", API + "/chunks/c1/transcripts/s1", None),
        ("clear-floor --runner r1", "POST", API + "/runner/floor/clear", {"by": "operator"}),
    ]:
        _, error = run(command.split(), [LIST, (method, path, disabled, 403, request)], code=1)
        assert error.endswith(": disabled (urn:blizzard:problem:flag-off)\n")
    run(
        ["transcript", "get", "c1", "s1"],
        [
            LIST,
            (
                "GET",
                API + "/chunks/c1/transcripts/s1",
                {"type": "urn:blizzard:problem:transcript-segment-not-found"},
                404,
            ),
        ],
        code=1,
    )
    run(["tick", "--host"], [HEALTH, ("POST", HOST + "/ticks", disabled, 403)], local=True, code=1)
    run(
        ["tick"],
        [
            HEALTH,
            LIST,
            (
                "POST",
                API + "/ticks",
                {"started_at": "now", "finished_at": "now", "outcome": "completed", "error": None},
            ),
        ],
        local=True,
    )
    _, error = run(["status"], [LIST, ("GET", API + "/runner", disabled, 403)], code=1)
    assert error == "error: disabled\n"
    view = {
        "takeover_id": "t1",
        "workdir": str(home),
        "command": 'echo "$TEST_VALUE"; exit 23',
        "env": {"TEST_VALUE": "child"},
        "harness_id": None,
    }
    release = ("PATCH", take + "/t1", {"ended": True, "takeover_id": "t1"})
    out, _ = run(["takeover", "c1", "--force"], [LIST, ("POST", take, view, 201, {"force": True}), release], code=23)
    assert out.endswith("\nchild\n")
    for sig, code in (("INT", 130), ("TERM", 143), ("HUP", 129)):
        interrupted = dict(view, command=f'kill -{sig} "$PPID"; exec sleep 5')
        run(
            ["takeover", "c1"],
            [LIST, ("POST", take, interrupted, 201, {"force": False}), release],
            code=code,
            compare=False,
        )
    invalid_env = dict(view, env={"BAD=NAME": "secret-env-value"})
    out, err = run(
        ["takeover", "c1"],
        [LIST, ("POST", take, invalid_env, 201, {"force": False}), release],
        code=1,
        compare=False,
    )
    assert "secret-env-value" not in out + err
    run(
        ["takeover", "c1"],
        [LIST, ("POST", take, dict(view, workdir=str(home / "absent")), 201, {"force": False}), release],
        code=1,
        compare=False,
    )
    run(["takeover", "c1", "--end"], [LIST, ("GET", API + "/takeovers", EMPTY)])
    opened = {
        "items": [{"chunk_id": "c1", "harness_id": None, "takeover_id": "t1", "held_since": "2026-01-01T00:00:00Z"}]
    }
    run(
        ["takeover", "c1", "--end"],
        [
            LIST,
            ("GET", API + "/takeovers", opened),
            ("PATCH", take + "/t1", {"type": "urn:blizzard:problem:takeover-ended"}, 409),
        ],
    )
    _, error = run(
        ["takeover", "c1"],
        [
            LIST,
            ("POST", take, dict(view, command="exit 0"), 201, {"force": False}),
            ("PATCH", take + "/t1", {"detail": "offline"}, 503),
        ],
        code=1,
        compare=False,
    )
    assert "offline" in error and "takeover c1 --end" in error
    run(["takeover", "c1", "--end", "--force"], [], code=2, compare=False)
    current = ("GET", API + "/settings", SETTINGS)
    body: dict[str, object] = {"set": {"limits": {"a": [1, 2]}}, "unset": []}
    out, _ = run(
        ["settings", "set", "limits", "{a=[1,2]}"],
        [LIST, current, ("PATCH", API + "/settings", dict(SETTINGS, revision=5), 200, body, "4")],
    )
    assert json.loads(out)["revision"] == 5
    run(["settings", "get", "absent"], [LIST, current], code=1)
    run(
        ["settings", "unset", "limits"],
        [
            LIST,
            current,
            ("PATCH", API + "/settings", {"detail": "revision changed"}, 412, {"set": {}, "unset": ["limits"]}, "4"),
        ],
        code=1,
    )
    _, error = run(
        ["settings", "unset", "limits"], [LIST, ("GET", API + "/settings", {"revision": 4})], code=1, compare=False
    )
    assert "GET /runners/r1/api/settings: unreadable answer" in error, error
    run(["settings", "get", "--host"], [("GET", HOST + "/settings", SETTINGS)])
    run(["settings", "set", "a", "[nan]"], [], code=2, compare=False)
    run(["settings", "get", "--host", "--runner", "lake"], [], code=2, compare=False)
    run(
        ["prompt", "clear", "--runner", "r1"],
        [SPACES, ("DELETE", HOST + "/workspaces/w2/prompt", {"prompt": "", "source": "none"})],
    )
    (home / "winter-host.toml").write_text(CONFIG.replace('project = "p1"', 'project = " "'))
    run(["prompt", "clear"], [], code=1, compare=False)
    (home / "winter-host.toml").write_text(CONFIG)
    run(
        ["prompt", "clear"],
        [
            HEALTH,
            SPACES,
            HEALTH,
            ("GET", HOST + "/workspaces/w2", dict(WORKSPACE, workspace_id="w2")),
            (
                "PATCH",
                HOST + "/workspaces/w2",
                dict(WORKSPACE, revision=5, workspace_id="w2"),
                200,
                {"prompt": None, "prompt_file": None, "prompt_package": None},
                "4",
            ),
        ],
        local=True,
    )
    run(
        ["pause", "--by", "ops"],
        [
            LIST,
            (
                "PATCH",
                API + "/runner",
                {"paused": True, "hub_paused": False, "local_paused": True, "runner_name": "lake", "runner_id": "r1"},
                200,
                {"by": "ops", "paused": True},
            ),
        ],
    )
    status: list[Step] = [
        LIST,
        ("GET", API + "/runner", STATUS),
        ("GET", API + "/leases", EMPTY),
        ("GET", HOST + "/environments", {"workspaces": []}),
        ("GET", API + "/asks?open=true", EMPTY),
        ("GET", API + "/escalations", EMPTY),
        ("GET", API + "/takeovers", EMPTY),
        ("GET", HOST + "/subscriptions", EMPTY),
        ("GET", API + "/traces/status", {}, 503),
        (
            "GET",
            API + "/gate-decisions",
            {"type": "urn:blizzard:problem:forbidden", "title": "Forbidden", "detail": "not this runner's hub"},
            403,
        ),
    ]
    out, _ = run(["status", "--json"], status)
    view = json.loads(out)
    assert view["traces"] == {"state": "unavailable", "status": 503, "type": None, "message": None}
    assert view["gate_decisions"] == {
        "state": "unavailable",
        "status": 403,
        "type": "urn:blizzard:problem:forbidden",
        "message": "not this runner's hub",
    }
    out, _ = run(["status"], status)
    assert "gate decisions: unavailable — not this runner's hub (urn:blizzard:problem:forbidden)" in out
    assert out.endswith("\nharness telemetry: unavailable — HTTP 503\n"), out
    out, err = run(["status", "--json"], [LIST, ("GET", API + "/runner", {"detail": "busy"}, 503)], code=1)
    assert not err and json.loads(out)["error"]["message"] == "status: busy"
    test: dict[str, object] = {
        "id": "s1",
        "harness": "demo",
        "settled": False,
        "checks": [],
        "status": "running",
        "error": None,
    }
    run(
        ["selftest", "demo"],
        [
            LIST,
            ("POST", API + "/selftests", test, 201, {"harness": "demo"}),
            (
                "GET",
                API + "/selftests/s1",
                dict(
                    test,
                    settled=True,
                    status="failed",
                    error="timeout",
                    checks=[{"name": "spawn", "passed": False, "detail": "late"}],
                ),
            ),
        ],
        code=1,
    )
    trace = {
        "state": "enabled",
        "cursor_at": None,
        "endpoint": None,
        "harness_telemetry": None,
        "lag_seconds": None,
        "last_error_at": None,
        "last_error_message": None,
        "last_error_ongoing": False,
        "last_export_at": None,
        "last_export_span_count": None,
        "receiver": None,
        "rejected_setting": None,
        "rejected_value": None,
        "replay_max_window_seconds": 60,
    }
    for endpoint, safe in (
        ("https://secret:secret@collector.invalid:4318/secret?secret#secret", "https://collector.invalid:4318"),
        ("not a URL/secret", "[redacted]"),
        ("https:///secret", "[redacted]"),
        ("https://secret\\@collector.invalid", "[redacted]"),
        ("file:///secret", "[redacted]"),
    ):
        answer = dict(trace, endpoint=endpoint)
        traced: Step = ("GET", API + "/traces/status", answer)
        for command, steps in (
            (["traces", "status"], [LIST, traced]),
            (["status"], [*status[:-2], traced, status[-1]]),
        ):
            text, err = run(command, steps, compare=False)
            assert "secret" not in text + err
            if command[0] == "traces":
                assert f"exporting to {safe}" in text
            out, err = run([*command, "--json"], steps, compare=False)
            assert "secret" not in out + err
            result = json.loads(out)
            projected = result if command[0] == "traces" else result["traces"]["answer"]
            assert projected == dict(trace, endpoint=safe)
    args = ["traces", "replay", "--since", "2025-01-01T00:00:00Z", "--until", "2025-01-01T00:01:30Z", "--dry-run"]
    replay = ("POST", API + "/traces/replay", {"leases": 2, "spans": 4, "batches": 1, "dry_run": True}, 200)
    out, _ = run(
        args,
        [
            LIST,
            ("GET", API + "/traces/status", trace),
            (*replay, {"since": "2025-01-01T00:00:00+00:00", "until": "2025-01-01T00:01:00+00:00", "dry_run": True}),
            (*replay, {"since": "2025-01-01T00:01:00+00:00", "until": "2025-01-01T00:01:30+00:00", "dry_run": True}),
        ],
    )
    assert "4 leases, 8 spans in 2 batches" in out
    run(
        ["workspace", "edit", "w1", "max_environments=3", "--unset", "base_branch"],
        [
            HEALTH,
            ("GET", HOST + "/workspaces/w1", WORKSPACE),
            (
                "PATCH",
                HOST + "/workspaces/w1",
                dict(WORKSPACE, revision=5),
                200,
                {"max_environments": 3, "base_branch": None},
                "4",
            ),
        ],
        local=True,
    )
    run(
        ["token", "set", "--runner", "lake"],
        [HEALTH, LIST, ("PUT", HOST + "/runners/r1/token", None, 204, {"token": "fake"})],
        local=True,
        stdin="fake\r\n",
    )
    run(["token", "set"], [], local=True, stdin="\r\n", code=1)
    token_path = HOST + "/runners/r1/token"
    _, error = run(
        ["token", "set"],
        [HEALTH, LIST, ("PUT", token_path, disabled, 403, {"token": "fake"})],
        local=True,
        stdin="fake",
        code=1,
    )
    refused = "error: token set: the host refused runner lake's token"
    assert error == refused + ": disabled (urn:blizzard:problem:flag-off)\n"
    secret = "secret-prefix/secret-suffix"
    for problem, suffix in (
        ({"type": "urn:blizzard:problem:secret-prefix", "detail": "secret-suffix"}, ""),
        ({"title": "secret-prefix%2Fsecret-suffix"}, ""),
        (dict(disabled, detail="secret-prefix%2Fsecret-suffix"), ": disabled (urn:blizzard:problem:flag-off)"),
        (
            {"type": "urn:blizzard:problem:token-blank", "detail": {"message": secret}},
            ": a secret value must not be blank (urn:blizzard:problem:token-blank)",
        ),
    ):
        out, err = run(
            ["token", "set"],
            [HEALTH, LIST, ("PUT", token_path, problem, 422, {"token": secret})],
            local=True,
            stdin=secret,
            code=1,
            compare=False,
        )
        assert not out and err == refused + suffix + "\n"
    run(
        ["token", "set"],
        [HEALTH, ("GET", HOST + "/runners", {"items": [RUNNER, dict(RUNNER, name="sky", runner_id="r2")]})],
        local=True,
        stdin="fake",
        code=1,
    )
    run(
        ["retire", "--runner", "lake", "--force"],
        [
            HEALTH,
            LIST,
            (
                "POST",
                HOST + "/runners/r1/retire",
                dict(RUNNER, already=False, released_chunk_ids=["c1"]),
                200,
                {"force": True},
            ),
        ],
        local=True,
    )
    # Live retirement uses the daemon's host token, even when the shell has none.
    retirement: list[Step] = [
        HEALTH,
        LIST,
        (
            "POST",
            HOST + "/runners/r1/retire",
            dict(RUNNER, already=False, released_chunk_ids=[]),
            200,
            {"force": False},
        ),
    ]
    retire = ["retire", "--runner", "lake"]
    run(retire, retirement, local=True, token=False, compare=False)
    run(
        ["add", "lake", "--project", "p1"],
        [HEALTH, SPACES, ("GET", HOST + "/subscriptions", EMPTY)],
        local=True,
        code=1,
    )
    add = [
        "add",
        "lake",
        "--project",
        "p1",
        "--project",
        "p2",
        "--workspace",
        "w2",
        "--workspace",
        "w1",
        "--agents",
        "2",
        "--agents",
        "3",
    ]
    addition: list[Step] = [
        HEALTH,
        SPACES,
        ("GET", HOST + "/subscriptions", EMPTY),
        (
            "POST",
            HOST + "/runners",
            RUNNER,
            200,
            {
                "name": "lake",
                "settings": {"agents": 5},
                "projects": [{"project": "p1", "workspace": "w2"}, {"project": "p2", "workspace": "w1"}],
            },
        ),
    ]
    run(add, addition, local=True)
    for configured, safe in (
        (
            "https://secret-user:secret-pass@hub.invalid:9443/secret-path?secret-query#secret-fragment",
            "https://hub.invalid:9443",
        ),
        ("https:///secret", "[redacted]"),
        ("https://secret\\@hub.invalid", "[redacted]"),
        ("not a URL/secret", "[redacted]"),
    ):
        (home / "winter-host.toml").write_text(CONFIG.replace('"http://hub.invalid"', json.dumps(configured)))
        for command, steps, needs_token in ((add, addition, True), (retire, retirement, False)):
            out, err = run(command, steps, local=True, token=needs_token, compare=False)
            assert "secret" not in out + err
            assert f" at {safe} through the running host" in out


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        with (
            HTTPServer(("127.0.0.1", 0), Peer) as tcp,
            socketserver.UnixStreamServer(str(home / "host.sock"), Peer) as uds,
        ):
            for server in (tcp, uds):
                threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                check(home, tcp.server_port)
            finally:
                for server in (tcp, uds):
                    server.shutdown()
