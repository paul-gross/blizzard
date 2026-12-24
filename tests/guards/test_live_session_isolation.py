"""The suite, run inside a fleet worker's own session, sends that session's runner and hub nothing."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from collections.abc import Generator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from tests.support.repo_files import repo_root
from winter_fleet.foundation.setting_names import HUB_SETTINGS, HUB_TOKEN_PREFIX, RUNNER_SETTINGS
from winter_fleet.foundation.worker_identity import IDENTITY_NAMES, TRACEPARENT

_IMPORTS = "tests/unit/runner/cli/test_worker_container_imports.py"
_INVOCATION = f"{_IMPORTS}::test_worker_invocation_constructs_its_graph_without_daemon_imports"

#: Real worker commands in subprocesses that inherit the environ, one of each kind that writes, and in-process ones.
_WORKER_TESTS = [
    f"{_INVOCATION}[ask question]",
    f"{_INVOCATION}[attach --name]",
    f"{_INVOCATION}[artifact create]",
    f"{_INVOCATION}[artifact commit]",
    f"{_INVOCATION}[heartbeat]",
    f"{_INVOCATION}[session-end]",
    "tests/component/runner/cli/test_worker_command_scope.py",
]


@contextmanager
def _live_stand_in() -> Generator[tuple[str, list[str]]]:
    """A loopback server that refuses, and records, every request."""
    requests: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def _refuse(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            requests.append(f"{self.command} {self.path}")
            self.send_response(500)
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _refuse

        def log_message(self, format: str, *args: object) -> None:
            return

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_address[1]}", requests
        finally:
            server.shutdown()
            thread.join()


def _worker_session(url: str) -> dict[str, str]:
    """This process's environ plus every variable a live session could name, in both spellings, pointing at ``url``."""
    pairs = [
        *((name.current, name.deprecated) for name in IDENTITY_NAMES if name != TRACEPARENT),
        *(pair.envvars for pair in (*HUB_SETTINGS.pairs, *RUNNER_SETTINGS.pairs)),
        tuple(f"{prefix}LIVE" for prefix in HUB_TOKEN_PREFIX.envvars),
    ]
    session = {name: url if name.endswith("_URL") else "live" for pair in pairs for name in pair}
    session |= dict.fromkeys(TRACEPARENT.spellings, f"00-{'a' * 32}-{'b' * 16}-01")
    session |= {f"{prefix}EXPORTER_OTLP_ENDPOINT": url for prefix in ("OTEL_", "WINTER_OTEL_")}
    ambient = {name: value for name, value in os.environ.items() if not name.startswith("PYTEST_")}
    return ambient | session


def test_worker_commands_the_suite_runs_never_reach_the_session_it_runs_in() -> None:
    with _live_stand_in() as (url, requests):
        environ = _worker_session(url)
        # The control: outside the suite, the same environ does take a worker command to the stand-in.
        command = [sys.executable, "-c", "from winter_fleet.cli.main import blizzard; blizzard()", "runner", "ask", "?"]
        subprocess.run(command, env=environ, cwd=repo_root(), capture_output=True, timeout=60)
        assert any(request.startswith("POST ") for request in requests)
        requests.clear()

        result = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:xdist", *_WORKER_TESTS],
            env=environ,
            cwd=repo_root(),
            capture_output=True,
            text=True,
            timeout=300,
        )

        assert requests == []
        assert result.returncode == 0, result.stdout + result.stderr
