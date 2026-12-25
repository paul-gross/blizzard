#!/usr/bin/env python3
"""Compare both worker CLIs on synthetic leases. Run after cargo build -p winter-runner."""

import json
import shlex
import subprocess
import tempfile
import threading
import unittest
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import NamedTuple, cast

from native import comparable

ROOT = Path(__file__).resolve().parents[2]
REFERENCE = [ROOT / "tests/fleet-cli/reference", "runner"]
RUNNER = [ROOT / "target/debug/winter-runner"]
BASE = "/api/leases/synthetic/"
ASSET = {"name": "a/b +", "kind": "asset", "scope": "node", "content": "é\n", "extra": 1}
STAGED = [{"name": "draft", "content": "雪", "extra": True}]
COMMIT = "artifact commit --env dev --repo repo --branch topic --commit abc"
DENIED = {"detail": "try again"}
ACK = {"lease_id": "synthetic", "recorded": True}
FINDING = {
    "finding_id": "a/b+",
    "routine_name": "review",
    "scope_slug": "code",
    "class": "bug",
    "locus": "file",
    "summary": "雪",
    "introduced": None,
    "introduced_at": None,
    "first_observed_at": None,
    "live": True,
    "state": "live",
    "note": None,
    "last_seen_at": None,
    "observed_count": 1,
    "source": "routine",
    "severity": None,
    "raised_by_chunk_id": None,
    "exit": None,
    "project_id": None,
    "project_slug": None,
    "project_name": None,
    "extra": "raw",
}


class Call(NamedTuple):
    path: str
    answer: object
    status: int = 200
    method: str = "GET"
    body: object = None


def scenarios() -> Iterator[tuple[str, list[Call]]]:
    yield "heartbeat", [Call("/api/heartbeat", ACK, 200, "POST", {"lease_id": "synthetic"})]
    yield "session-end", [Call("session-end", ACK, 200, "POST")]
    yield (
        "ask why --options a||b",
        [Call("asks", dict(ACK, question_id="q"), 201, "POST", {"question": "why", "options": ["a", "b"]})],
    )
    yield "ask why", [Call("asks", dict(ACK, question_id=""), 201, "POST", {"question": "why"})]
    for resource in ("history", "notes", "asks"):
        yield f"chunk {resource}", [Call(resource, [])]
    for command in ("work-items", "pm-items"):
        yield command + " chunk", [Call("/api/chunks/chunk/work-items", {"items": [], "extra": "raw"})]
    yield "scope list", [Call("scopes", [])]
    yield "finding list", [Call("findings", [FINDING])]
    yield "finding get a/b+", [Call("findings/a%2Fb%2B", FINDING)]
    yield "garden findings", [Call("garden/findings", [FINDING])]
    yield "garden proposals", [Call("garden/proposals?state=open", [])]
    yield "garden proposals --state all", [Call("garden/proposals?state=all", [])]
    for report in (
        "counts files",
        "counts skills",
        "counts nodes",
        "counts agent-types",
        "spend nodes",
        "spend graphs",
    ):
        args = " --since 2025-01-01 --until 2025-02-01T02:00:00.123+02:00"
        query = "?since=2025-01-01T05%3A00%3A00%2B00%3A00&until=2025-02-01T00%3A00%3A00.123000%2B00%3A00"
        if report.endswith("files"):
            args += " --limit 007"
            query += "&limit=7"
        if report.endswith(("nodes", "graphs")):
            args += " --by-name"
            query += "&by_name=true"
        payload: dict[str, object] = {report.split()[0]: [], "extra": "raw"}
        yield "analytics " + report + args, [Call("analytics/" + report.replace(" ", "/") + query, payload)]
    yield "analytics counts files --since invalid", []
    yield "analytics spend nodes --since 2025-02-31T00:00:00Z", []
    for command in ("artifact create", "attach"):
        answer = {"recorded": True, "name": "draft", "bytes": 3, "lease_id": "synthetic"}
        yield command + " --name draft", [Call("attachments", answer, 200, "POST", {"name": "draft", "content": "雪"})]
    answer = {"recorded": True, "lease_id": "synthetic", "repo": "repo", "environment_id": "dev", "note": "saved"}
    yield (
        COMMIT,
        [
            Call(
                "git-commits",
                answer,
                200,
                "POST",
                {"repo": "repo", "environment_id": "dev", "branch": "topic", "commit": "abc"},
            )
        ],
    )
    yield "artifact list --all-epochs", [Call("artifacts?all_epochs=true", [ASSET]), Call("attachments", STAGED)]
    yield "artifact list --content --scope graph", [Call("artifacts?scope=graph", [dict(ASSET, scope="graph")])]
    yield "artifact list", [Call("artifacts", [ASSET]), Call("attachments", DENIED, 403)]
    yield "artifact staged", [Call("attachments", STAGED)]
    yield "artifact staged --content", [Call("attachments", STAGED)]
    yield (
        "artifact get --name a/b+ --node n --scope node --epoch 2",
        [Call("artifacts/a/b%2B?node=n&scope=node&epoch=2", ASSET)],
    )
    for kind in ("asset", "git_commit", "future"):
        yield (
            "artifact get draft --content",
            [Call("artifacts/draft", dict(ASSET, kind=kind, content="雪" if kind == "asset" else None))],
        )
    miss = Call("artifacts/draft", DENIED, 404)
    yield "artifact get draft", [miss]
    yield "artifact get draft --scope node", [miss._replace(path="artifacts/draft?scope=node")]
    yield "artifact get draft --epoch ' 0 '", [miss._replace(path="artifacts/draft?epoch=0")]
    yield "artifact get draft --epoch 1", [miss._replace(path="artifacts/draft?epoch=1")]
    yield "artifact get draft --scope graph", [miss._replace(path="artifacts/draft?scope=graph")]
    yield "artifact get draft", [miss._replace(status=409)]
    yield "artifact get draft --name other", []
    yield "artifact create --name draft --scope graph", []
    yield "artifact staged --scope system", []
    yield "artifact staged", [Call("attachments", [{"name": "broken"}])]
    yield "artifact list", [Call("artifacts", []), Call("attachments", [{}])]
    yield "artifact create --name draft", []


SPELLINGS = {
    "WR": {"url": "WR_WORKER_URL", "token": "WR_LEASE_TOKEN", "lease": "WR_LEASE_ID", "elicitation": "WR_ELICITATION"},
    "BLIZZARD": {
        "url": "BLIZZARD_RUNNER_URL",
        "token": "BLIZZARD_LEASE_TOKEN",
        "lease": "BLIZZARD_LEASE_ID",
        "elicitation": "BLIZZARD_ELICITATION",
    },
}
#: Operator credentials a worker shell might also carry; a worker call never presents them.
OPERATOR = {"WR_HOST_TOKEN": "operator-secret", "BZ_HOST_TOKEN": "operator-secret", "WR_URL": "http://127.0.0.1:9"}


class WorkerCommands(unittest.TestCase):
    def test_either_identity_spelling_scopes_the_same_worker_call(self) -> None:
        for spellings in (("WR",), ("BLIZZARD",), ("WR", "BLIZZARD")):
            for command, calls in (
                ("scope list", [Call("scopes", [])]),
                ("heartbeat", [Call("/api/heartbeat", ACK, 200, "POST", {"lease_id": "synthetic"})]),
                ("work-items chunk", [Call("/api/chunks/chunk/work-items", {"items": [], "extra": "raw"})]),
            ):
                with self.subTest(spellings=spellings, command=command):
                    self.compare(command, calls, spellings=spellings)
            with self.subTest(spellings=spellings, elicitation=True):
                self.compare("session-end", [], elicitation=True, spellings=spellings)

    def test_an_empty_winter_identity_reads_as_unset_beside_its_deprecated_spelling(self) -> None:
        empty = {SPELLINGS["WR"][key]: "" for key in ("url", "token", "lease")}
        self.compare("scope list", [Call("scopes", [])], spellings=("BLIZZARD",), extra=empty)

    def test_a_denied_lease_ends_the_call_without_operator_credentials(self) -> None:
        for spellings in (("WR",), ("BLIZZARD",)):
            with self.subTest(spellings=spellings):
                self.compare("scope list", [Call("scopes", DENIED, 403)], spellings=spellings, extra=OPERATOR)

    def test_disagreeing_identity_spellings_refuse_before_any_request(self) -> None:
        events: list[str] = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                events.append(self.path)
                self.send_response(500)
                self.end_headers()

            do_POST = do_GET

            def log_message(self, format: str, *args: object) -> None:
                pass

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
            thread.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}"
                for executable in (REFERENCE, RUNNER):
                    with self.subTest(executable=executable[0]), tempfile.TemporaryDirectory() as home:
                        result = subprocess.run(
                            [*executable, "scope", "list"],
                            cwd=home,
                            env={
                                "HOME": home,
                                "PATH": "/usr/bin:/bin",
                                "PYTHONDONTWRITEBYTECODE": "1",
                                "WR_WORKER_URL": url,
                                "BLIZZARD_RUNNER_URL": url,
                                "WR_LEASE_ID": "synthetic",
                                "WR_LEASE_TOKEN": "token-one",
                                "BLIZZARD_LEASE_TOKEN": "token-two",
                            },
                            timeout=15,
                            capture_output=True,
                        )
                        self.assertNotEqual(result.returncode, 0)
                        self.assertIn(b"WR_LEASE_TOKEN and BLIZZARD_LEASE_TOKEN are both set and differ", result.stderr)
                        self.assertNotIn(b"token-one", result.stderr + result.stdout)
                        self.assertNotIn(b"token-two", result.stderr + result.stdout)
                self.assertEqual(events, [])
            finally:
                server.shutdown()
                thread.join()

    def test_hidden_aliases(self) -> None:
        for executable in (REFERENCE, RUNNER):
            with tempfile.TemporaryDirectory() as home:
                help_text = subprocess.check_output(
                    [*executable, "--help"],
                    cwd=home,
                    env={"HOME": home, "PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"},
                ).split()
            self.assertIn(b"work-items", help_text)
            self.assertNotIn(b"pm-items", help_text)
            self.assertNotIn(b"attach", help_text)

    def test_workers(self) -> None:
        for command, calls in scenarios():
            with self.subTest(command=command, calls=calls):
                self.compare(command, calls)
            if calls and calls[0].status in (200, 201) and len(calls) == 1:
                with self.subTest(refusal=command):
                    self.compare(command, [calls[0]._replace(status=403, answer=DENIED)])
                if command.startswith(("artifact create", "attach", "artifact commit")):
                    with self.subTest(malformed=command):
                        self.compare(command, [calls[0]._replace(answer={})])
        for command in ("heartbeat", "session-end", "ask why", "artifact get draft", "scope list"):
            with self.subTest(no_identity=command):
                self.compare(command, [], identity=False)
        self.compare("session-end", [], elicitation=True)

    def test_malformed_worker_successes(self) -> None:
        # The Python context verbs echo unchecked wire text. Rust rejects bad rows before printing anything.
        for command, calls in scenarios():
            if not calls or calls[0].status not in (200, 201):
                continue
            call = calls[0]
            bad = {"unexpected": "private-body"}
            with self.subTest(command=command):
                self.compare(
                    command, [call._replace(answer=[bad] if isinstance(call.answer, list) else bad)], malformed=True
                )

    def test_positional_artifacts(self) -> None:
        row = [None, None, "private-body", None, "asset", "draft", None, None, "graph"]
        self.compare("artifact get draft --content", [Call("artifacts/draft", row)], malformed=True)
        self.compare("artifact list --scope graph", [Call("artifacts?scope=graph", [ASSET, row])], malformed=True)

    def test_contradictory_acknowledgements(self) -> None:
        for command, calls in scenarios():
            if not calls or calls[0].method != "POST":
                continue
            call = calls[0]
            with self.subTest(command=command):
                answer = dict(cast(dict[str, object], call.answer), recorded=False)
                self.compare(command, [call._replace(answer=answer)], malformed=True)

    def test_reflected_token(self) -> None:
        denied = {"detail": "rejected fake"}
        self.compare("session-end", [Call("session-end", denied, 403, "POST")], reflected=True)
        self.compare("scope list", [Call("scopes", denied, 403)], reflected=True)
        self.compare("artifact list", [Call("artifacts", []), Call("attachments", denied, 403)], reflected=True)

    def compare(
        self,
        command: str,
        calls: list[Call],
        identity: bool = True,
        elicitation: bool = False,
        malformed: bool = False,
        reflected: bool = False,
        spellings: tuple[str, ...] = ("BLIZZARD",),
        extra: dict[str, str] | None = None,
    ) -> None:
        events: list[tuple[str, str, str | None, str | None, object]] = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                data = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                call = calls[len(events)] if len(events) < len(calls) else Call("", {}, 500)
                events.append(
                    (
                        self.command,
                        self.path,
                        self.headers.get("X-Winter-Lease-Token"),
                        self.headers.get("Authorization"),
                        json.loads(data) if data else None,
                    )
                )
                self.send_response(call.status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(call.answer).encode())

            do_POST = do_GET

            def log_message(self, format: str, *args: object) -> None:
                pass

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
            thread.start()
            try:
                results: list[tuple[int, object, bytes]] = []
                # Python probes staging on a bare 404. The Runner contract
                # identifies no such refusal; Rust must stop at the first call.
                no_probe = bool(
                    calls
                    and calls[0].status == 404
                    and command in ("artifact get draft", "artifact get draft --scope node")
                )
                for executable in [RUNNER] if no_probe or malformed or reflected else [REFERENCE, RUNNER]:
                    events.clear()
                    with tempfile.TemporaryDirectory() as home:
                        env = {
                            "HOME": home,
                            "PATH": "/usr/bin:/bin",
                            "TZ": "America/New_York",
                            "PYTHONDONTWRITEBYTECODE": "1",
                        }
                        for spelling in spellings:
                            names = SPELLINGS[spelling]
                            if identity:
                                env[names["url"]] = f"http://127.0.0.1:{server.server_port}"
                                env[names["token"]] = "fake"
                                if not command.startswith(("work-items", "pm-items")):
                                    env[names["lease"]] = "synthetic"
                            if elicitation:
                                env[names["elicitation"]] = "1"
                        env.update(extra or {})
                        result = subprocess.run(
                            [*executable, *shlex.split(command)],
                            cwd=home,
                            env=env,
                            timeout=15,
                            capture_output=True,
                            input="雪".encode() if calls else b"",
                        )
                    self.assertEqual(
                        events,
                        [
                            (c.method, c.path if c.path.startswith("/") else BASE + c.path, "fake", None, c.body)
                            for c in calls
                        ],
                        result.stderr,
                    )
                    output = result.stdout
                    if output and (command.startswith("artifact list") or command == "artifact staged"):
                        output = json.loads(output)
                    results.append(
                        (
                            result.returncode,
                            output,
                            comparable(
                                result.stderr.replace(b"`blizzard runner", b"`winter runner").replace(
                                    b"blizzard runner", b"winter-runner"
                                ),
                                result.returncode,
                                native=executable == RUNNER,
                            ),
                        )
                    )
                if reflected:
                    code, output, error = results[0]
                    self.assertEqual(code, 1 if command == "scope list" else 0)
                    self.assertEqual(output, [] if command == "artifact list" else b"")
                    self.assertIn(b"rejected [redacted]", error)
                    self.assertNotIn(b"fake", error)
                elif malformed:
                    code, output, error = results[0]
                    self.assertEqual(code, 0 if command in ("heartbeat", "session-end") else 1)
                    self.assertEqual(output, b"")
                    self.assertIn(b"unreadable answer from the runner", error)
                    self.assertRegex(error, rb"(GET|POST) /\S+: unreadable answer from the runner")
                    self.assertNotIn(b"private-body", error)
                elif no_probe:
                    self.assertEqual(results, [(1, b"", b"Error: artifact get: could not read 'draft' (try again)\n")])
                else:
                    self.assertEqual(*results)
            finally:
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    unittest.main()
