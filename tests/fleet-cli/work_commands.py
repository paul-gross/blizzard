"""Run against target/debug/winter-hub; pass --reference to also check shared behavior against Python."""

import json
import shlex
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, NamedTuple

from native import comparable

ROOT = Path(__file__).resolve().parents[2]
WIRE = json.loads(Path(__file__).with_name("wire.json").read_text())
PROJECT = {"project_id": "p", "project_slug": "alpha", "project_name": "Café"}
PROBLEM = "urn:blizzard:problem:"


class Call(NamedTuple):
    method: str
    path: str
    status: int
    response: Any
    body: Any = None
    if_match: str | None = None


def check(
    command: str,
    *script: Call,
    stdout: str = "",
    stderr: str = "",
    code: int = 0,
    stdin: str = "",
    reference: bool = True,
) -> None:
    programs: list[list[Path | str]] = [[ROOT / "target/debug/winter-hub"]]
    if reference and "--reference" in sys.argv:
        programs.append([ROOT / "tests/fleet-cli/reference", "hub"])
    requests: list[tuple[str, str, object, str | None, str | None]] = []
    revisions: list[str | None] = []
    for program in programs:
        requests.clear()
        revisions.clear()

        class Peer(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def respond(self) -> None:
                data = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                requests.append(
                    (
                        self.command,
                        self.path,
                        json.loads(data) if data else None,
                        self.headers.get("X-Winter-Tenant"),
                        self.headers.get("Authorization"),
                    )
                )
                revisions.append(self.headers.get("If-Match"))
                if len(requests) > len(script):
                    self.send_error(500)
                    return
                call = script[len(requests) - 1]
                if not call.status:
                    return
                self.send_response(call.status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(call.response).encode())

            do_POST = do_GET = do_DELETE = do_PATCH = do_PUT = respond

        with tempfile.TemporaryDirectory() as home, HTTPServer(("127.0.0.1", 0), Peer) as server:
            env = {
                "HOME": home,
                "PATH": "/usr/bin:/bin",
                "LANG": "C.UTF-8",
                "PYTHONDONTWRITEBYTECODE": "1",
                "BZ_HUB_URL": f"http://127.0.0.1:{server.server_port}",
                "BZ_HUB_TENANT": "ambient",
            }
            thread = threading.Thread(target=server.serve_forever, args=(0.01,))
            thread.start()
            try:
                result = subprocess.run(
                    [*program, *shlex.split(command), "--tenant", "team"],
                    env=env,
                    cwd=home,
                    input=stdin,
                    text=True,
                    capture_output=True,
                    timeout=10,
                )
            finally:
                server.shutdown()
                thread.join()
            expected = [(c.method, c.path, c.body, "team", None) for c in script]
            assert requests == expected, (result, requests, expected)
            for call, revision in zip(script, revisions, strict=True):
                if call.if_match is not None:
                    assert revision == call.if_match, (result, call, revision)
            assert result.returncode == code and result.stdout == stdout, result
            error = stderr.replace("<origin>", env["BZ_HUB_URL"])
            native = program == programs[0]
            shown = comparable(result.stderr, code, native)
            if not native and code == 2:
                assert result.stderr.endswith(error), result
            else:
                assert shown == comparable(error, code, native=False), result
            assert not any(Path(home).rglob("*")), result


def queue() -> None:
    repeated: dict[str, object] = {"chunks": [], "next_cursor": "again", "board_done_policy": None}
    check(
        "status --json",
        Call("GET", "/api/chunks?limit=100", 200, repeated),
        Call("GET", "/api/chunks?limit=100&cursor=again", 200, repeated),
        code=1,
        reference=False,
        stderr="Error: GET /chunks: repeated pagination cursor\n",
    )
    a, b = [
        dict(
            PROJECT,
            chunk_id=name,
            graph_id="g",
            position=n,
            environments_wanted=1,
            work_refs=[],
            blocked=None,
            blocked_elsewhere=False,
            urgency=None,
            repository_targets=None,
            shell_node=False,
        )
        for n, name in enumerate("ab")
    ]
    order = {"entries": [a, b]}
    check(
        "queue read --project alpha --json",
        Call("GET", "/api/queue?project=alpha&limit=1000", 200, {"entries": [a], "next_cursor": "a+"}),
        Call("GET", "/api/queue?project=alpha&limit=1000&cursor=a%2B", 200, {"entries": [b], "next_cursor": None}),
        stdout=json.dumps(order) + "\n",
    )
    # A hub of the release before omits the field added since.
    older = [{key: value for key, value in entry.items() if key != "blocked_elsewhere"} for entry in (a, b)]
    for command, path in (("queue read", "queue"), ("backlog read", "backlog")):
        check(
            f"{command} --json",
            Call("GET", f"/api/{path}?limit=1000", 200, {"entries": older, "next_cursor": None}),
            stdout=json.dumps({"entries": older}) + "\n",
        )
    # Opaque cursors must survive form encoding. Reject a non-adjacent cycle
    # without emitting a partial merged result, even after valid rows.
    cursor = "雪 ~*+/%"
    check(
        "queue read --json",
        Call("GET", "/api/queue?limit=1000", 200, {"entries": [a], "next_cursor": cursor}),
        Call(
            "GET",
            "/api/queue?limit=1000&cursor=%E9%9B%AA+~%2A%2B%2F%25",
            200,
            {"entries": [b], "next_cursor": "other"},
        ),
        Call("GET", "/api/queue?limit=1000&cursor=other", 200, {"entries": [], "next_cursor": cursor}),
        code=1,
        reference=False,
        stderr="Error: GET /queue: unreadable answer from the hub at <origin> (1 validation error)\n",
    )
    gap = {"chunk_id": "a", "placement": {"kind": "gap", "after_chunk_id": None, "before_chunk_id": "b"}}
    check(
        "queue move a --gap x y --gap - b --json",
        Call("POST", "/api/queue/placement", 200, order, gap),
        stdout=json.dumps(order) + "\n",
    )
    check(
        "queue move a --gap - b",
        Call("POST", "/api/queue/placement", 409, {"detail": "stale gap"}, gap),
        stderr="Error: stale gap (POST /queue/placement: the placement options need a hub that serves it)\n",
        code=1,
    )
    check(
        "queue move a --gap - b --json",
        Call("POST", "/api/queue/placement", 200, {"entries": [b]}, gap),
        stderr="Error: POST /queue/placement: unreadable answer from the hub at <origin> (1 validation error)\n",
        code=1,
        reference=False,
    )
    check(
        "backlog move c --between a b",
        Call(
            "POST",
            "/api/backlog/placement",
            409,
            {"detail": "bad order"},
            {"chunk_id": "c", "placement": {"kind": "between", "after_chunk_id": "a", "before_chunk_id": "b"}},
        ),
        code=1,
        stderr="Error: bad order (POST /backlog/placement: the placement options need a hub that serves it)\n",
    )
    chunks = [WIRE["ChunkSummary"]]
    policy = {"window_seconds": 172800, "floor": 10, "done_since": "2026-01-01T00:00:00Z"}
    check(
        "chunk list --json",
        Call(
            "GET",
            "/api/chunks?board_window=true&limit=100",
            200,
            {"chunks": [], "next_cursor": "c", "board_done_policy": policy},
        ),
        Call(
            "GET",
            "/api/chunks?board_window=true&limit=100&cursor=c",
            200,
            {"chunks": chunks, "next_cursor": None, "board_done_policy": policy},
        ),
        stdout=json.dumps(chunks) + "\n",
    )
    check(
        "chunk list --all --json",
        Call("GET", "/api/chunks?limit=100", 200, {"chunks": chunks, "next_cursor": None, "board_done_policy": None}),
        stdout=json.dumps(chunks) + "\n",
    )
    check(
        "queue set a b",
        Call("PUT", "/api/queue", 200, order, {"chunk_ids": ["a", "b"]}),
        stdout="queue order set (2 ready chunk(s))\n",
    )
    check(
        "queue move b 99",
        Call("GET", "/api/queue?limit=1000", 200, {"entries": [b], "next_cursor": "x"}),
        Call("GET", "/api/queue?limit=1000&cursor=x", 200, {"entries": [a], "next_cursor": None}),
        Call("POST", "/api/queue/position", 200, order, {"chunk_id": "b", "after_chunk_id": "a"}),
        stdout="moved b to position 1\n",
        reference=False,
        stderr="warning: numeric POSITION is deprecated — use --front, --after, --before, --between or --gap\n",
    )
    fact = {
        "id": 3,
        "flow_id": "f",
        "submission_id": "s",
        "chunk_id": "a",
        "kind": "submitted",
        "at": "now",
        "outcome": None,
        "revision": None,
        "verdict": None,
        "wait": False,
        "rework": False,
    }
    older = dict(fact, id=2)
    check(
        "flow get f --record --limit 2 --json",
        Call("GET", "/api/flows/f/record?limit=2", 200, {"facts": [fact], "next_before": 3}),
        Call("GET", "/api/flows/f/record?limit=1&before=3", 200, {"facts": [older], "next_before": 2}),
        stdout=json.dumps({"facts": [fact, older], "next_before": 2}) + "\n",
    )


def submit() -> None:
    check(
        "item delete hub#1 --json",
        stdin="bad\nn\n",
        code=1,
        stderr="Aborted!\n",
        stdout="withdraw hub:1? [y/N]: Error: invalid input\nwithdraw hub:1? [y/N]: ",
    )
    check("chunk delete c", code=1, stdout="delete c? this withdraws its hub item(s) too [y/N]: ", stderr="Aborted!\n")
    check(
        "item edit bad",
        code=2,
        stderr="Error: Invalid value for 'TOKEN': could not resolve 'bad' to a work source and ref (expected <source>:<ref> or <source>#<ref>)\n",
    )
    check(
        "item create --title t --body-file missing",
        code=1,
        stderr="Error: failed to read missing: [Errno 2] No such file or directory: 'missing'\n",
    )
    author = {
        "kind": "user",
        "user_id": "u",
        "login": "me",
        "runner_id": None,
        "runner_name": None,
        "chunk_id": None,
        "node_name": None,
    }
    item = {
        "source": "hub",
        "slug": "hub",
        "ref": "1",
        "label": "hub#1",
        "web_url": None,
        "author": author,
        "created_at": "now",
        "edited_at": "now",
        "closed_at": None,
        "closure": None,
        "title": "t",
        "body": "a\nb\n",
        "stated_priority": "normal",
    }
    check(
        "item create --title t --body-file - --project alpha",
        Call(
            "POST",
            "/api/work-sources/hub/items?project=alpha",
            201,
            dict(item, chunk_id="c"),
            {"title": "t", "body": "a\nb\n", "stated_priority": "normal"},
        ),
        stdin="a\r\nb\n",
        stdout="created hub#1 → chunk c\n",
    )
    check(
        "item edit ' hub # 1 ' --json",
        Call("PATCH", "/api/work-sources/hub/items/1", 200, dict(item, label=None), {}),
        stdout=json.dumps(dict(item, label=None)) + "\n",
    )
    check(
        "item delete hub:1 --yes", Call("DELETE", "/api/work-sources/hub/items/1", 200, item), stdout="withdrew hub#1\n"
    )
    check(
        "chunk delete c --yes",
        Call("DELETE", "/api/chunks/c", 202, None, {}),
        stdout="deleted c — its hub item(s), if any, withdrawn\n",
    )
    ingested = dict(PROJECT, chunk_id="c")
    check(
        "chunk ingest tracker:41 tracker:42 --project alpha --json",
        Call("POST", "/api/chunks", 201, ingested, {"tokens": ["tracker:41", "tracker:42"], "project": "alpha"}),
        stdout=json.dumps(ingested) + "\n",
    )
    check(
        "chunk ingest github:x github:y",
        Call(
            "POST",
            "/api/chunks",
            409,
            {
                "type": PROBLEM + "pointer-already-held",
                "source": "tracker",
                "slug": "issues",
                "ref": "41",
                "existing_chunk_id": "c",
            },
            {"tokens": ["x", "y"]},
        ),
        code=1,
        stderr="warning: the 'github:' pointer prefix is deprecated (in 'github:x') — resolving 'x' on its own\n"
        "warning: the 'github:' pointer prefix is deprecated (in 'github:y') — resolving 'y' on its own\n"
        "Error: pointer issues#41 already held by chunk c\n",
    )
    changes = {"graph_id": "g", "default_model": ["m2", "m1"], "default_harnesses": ["h2", "h1"]}
    patched = dict(
        ingested, **changes, environments_wanted=1, default_effort=None, urgency=None, intended_migration=None
    )
    check(
        "chunk set c --graph old --default-model m2 --default-harnesses h2 --graph g --default-model m1 --default-harnesses h1",
        Call("PATCH", "/api/chunks/c", 202, patched, changes),
        stdout="c: graph → g, default model → m2, m1, default harnesses → h2, h1\n",
    )
    check(
        "chunk depend c p",
        Call(
            "POST",
            "/api/chunks/c/dependencies",
            409,
            {"type": PROBLEM + "dependency-would-close-cycle", "dependent_chunk_id": "c", "prerequisite_chunk_id": "p"},
            {"prerequisite_chunk_id": "p"},
        ),
        code=1,
        stderr="Error: declaring c → p would close a cycle in the standing dependency graph\n",
    )
    check(
        "chunk migrate c --cancel",
        Call("PATCH", "/api/chunks/c", 202, patched, {"intended_migration": None}),
        stdout="cleared c's standing migration intent\n",
    )


def registry() -> None:
    token = {"runner_id": "sample", "token": "test-only"}
    added = dict(token, runner_name="dev-1")
    check(
        "runner add dev-1 --project z --host h --project a --json",
        Call("POST", "/api/runners", 201, added, {"name": "dev-1", "projects": ["z", "a"], "host_id": "h"}),
        stdout=json.dumps(added) + "\n",
    )
    preflight = Call("GET", "/api/runners/sample", 200, WIRE["RunnerRegistryView"])
    check(
        "runner enroll sample",
        preflight,
        Call("POST", "/api/runners/sample/enrollments", 201, token),
        reference=False,
        stdout="enrolled sample — its previous token no longer resolves\n"
        "bearer token, shown only once — on the runner's host, pipe it on stdin to "
        "`winter runner token set --runner sample`:\ntest-only\n",
    )
    check(
        "runner enroll sample",
        preflight,
        Call("POST", "/api/runners/sample/enrollments", 403, {"detail": "denied"}),
        reference=False,
        code=1,
        stderr="Error: denied\n",
    )
    check(
        "runner enroll sample",
        Call("GET", "/api/runners/sample", 403, {"detail": "denied"}),
        reference=False,
        code=1,
        stderr="Error: denied\n",
    )
    check(
        "runner add dev-1",
        Call("POST", "/api/runners", 201, added, {"name": "dev-1"}),
        stdout="added runner sample (dev-1) — never connected\n"
        "bearer token, shown only once — on the runner's host, pipe it on stdin to "
        "`winter runner token set --runner dev-1`:\ntest-only\n",
    )
    check(
        "runner-host enroll h",
        Call("POST", "/api/hosts/h/enrollments", 0, None),
        code=1,
        reference=False,
        stderr="Error: POST /hosts/h/enrollments: could not reach the hub at <origin>\n",
    )
    check(
        "runner-host adopt h r2 r1",
        Call("POST", "/api/hosts/h/adoptions", 409, {"detail": "already adopted"}, {"runner_ids": ["r2", "r1"]}),
        code=1,
        stderr="Error: already adopted\n",
    )
    host = {"host_id": "h", "host_name": "dev", "token": "test-only", "adopted": ["z", "a"]}
    check(
        "runner-host add dev --adopt z --adopt a --json",
        Call("POST", "/api/hosts", 201, host, {"name": "dev", "adopt": ["z", "a"]}),
        stdout=json.dumps(host) + "\n",
    )
    passed = dict(
        PROJECT,
        chunk_id="c",
        graph_id="g",
        position=1,
        urgency=None,
        reason="blocked",
        prerequisite="p",
        prerequisite_count=3,
    )
    scenario = {
        "next": None,
        "passed": [passed],
        "passed_total": 3,
        "unserved": 0,
        "if_holding": None,
        "held_at": [],
        "without_repository_targets": None,
    }
    check(
        "runner next sample",
        Call("GET", "/api/runners/sample/next-claim", 200, scenario),
        stdout="preparing at repository targets:\nnext  - (nothing in claim order this runner can use)\n  passed  1  c  urgency=-  blocked by p (+2 more)\n  ... and 2 more passed\nnot preparing at repository targets:\n  not reported by this hub\n",
    )


def host_order() -> None:
    for placement in ("", "--before a --after b", "--front --before a", "--after b --front"):
        check(f"runner-host move h {placement}", code=2, reference=False)
    moved: dict[str, Any] = {
        "host_id": "h",
        "host_name": "dev",
        "connection": "online",
        "online": True,
        "added_at": "t",
        "added_by": None,
        "registered_at": None,
        "last_seen_at": None,
        "url": None,
        "redirect_uris": [],
        "urls": [],
        "workspaces": [],
        "subscriptions": [],
        "enrolled": True,
        "retired": False,
        "retired_at": None,
        "retired_by": None,
        "runner_ids": [],
        "subscription_usage": [],
        "mark": None,
    }
    for option, body in (("--before a", {"before": "a"}), ("--after b", {"after": "b"}), ("--front", {"front": True})):
        check(
            f"runner-host move h {option} --json",
            Call("POST", "/api/hosts/h/move", 200, moved, body),
            reference=False,
            stdout=json.dumps(moved) + "\n",
        )
    line = "h  dev              online          runners=0\n"
    check(
        "runner-host move h --front",
        Call("POST", "/api/hosts/h/move", 200, moved, {"front": True}),
        reference=False,
        stdout=line + "  added=t by -\n  url=-  enrolled=True\n  workspaces=-\n  subscriptions=-\n  runners=-\n",
    )
    check(
        "runner-host move h --before missing",
        Call("POST", "/api/hosts/h/move", 404, {"detail": "host not found"}, {"before": "missing"}),
        reference=False,
        code=1,
        stderr="Error: host not found\n",
    )
    hosts = [moved, dict(moved, host_id="a", host_name="abc", added_at="earlier")]
    check(
        "runner-host list",
        Call("GET", "/api/hosts", 200, {"hosts": hosts}),
        reference=False,
        stdout=line + "a  abc              online          runners=0\n",
    )
    runners = [
        dict(WIRE["RunnerRegistryView"], runner_id=name, runner_name=name, host_id=host["host_id"])
        for name, host in zip(("z", "a"), hosts, strict=True)
    ]
    check(
        "runner list",
        Call("GET", "/api/runners", 200, {"runners": runners}),
        reference=False,
        stdout="z  z                never-connected ws=- [paused: hub+local]\n"
        "a  a                never-connected ws=- [paused: hub+local]\n",
    )


def direct_work() -> None:
    answer = {"answer": "Keep the current branch"}
    recorded = dict(answer, won=True, question_id="q", answered_at="now", answered_by="me")
    check(
        "question answer q 'Keep the current branch' --json",
        Call("POST", "/api/questions/q/answers", 201, recorded, answer),
        stdout=json.dumps(recorded) + "\n",
    )
    check(
        "question answer q yes",
        Call(
            "POST",
            "/api/questions/q/answers",
            409,
            dict(recorded, type=PROBLEM + "question-already-answered", won=False),
            {"answer": "yes"},
        ),
        code=1,
        stderr="Error: already answered by me: 'Keep the current branch'\n",
    )
    check(
        "question answer q yes --by ignored",
        Call("POST", "/api/questions/q/answers", 201, None, {"answer": "yes"}),
        stdout="answered q: 'yes' (the runner will resume the session)\n",
        reference=False,
        stderr="warning: --by is deprecated and ignored; the hub records the signed-in caller\n",
    )
    check(
        "question answer q 'a\x1bb'",
        Call("POST", "/api/questions/q/answers", 201, None, {"answer": "a\x1bb"}),
        stdout="answered q: 'a\\x1bb' (the runner will resume the session)\n",
    )
    check(
        "chunk migrate c --cancel --node n",
        code=2,
        stderr="Error: --cancel cannot be combined with --to-graph/--node\n",
    )
    choice = {"choice": "ship", "note": "ready"}
    check(
        "decision resolve d ship --note ready",
        Call(
            "POST",
            "/api/decisions/d/resolutions",
            200,
            dict(choice, decision_id="d", resolved_at="now", resolved_by="me", overrode_red_checks=True),
            choice,
        ),
        stdout="decision d resolved: ship (by me) — overrode red checks\n",
    )
    check(
        "chunk restart sample --note again",
        Call(
            "POST",
            "/api/chunks/sample/restart",
            202,
            dict(WIRE["ChunkSummary"], current_node_name="review"),
            {"node": None, "to_graph": None, "note": "again"},
        ),
        stdout="restarted sample at `review` — re-entering on a fresh session\n",
    )
    check(
        "chunk requeue c", Call("POST", "/api/chunks/c/requeues", 202, None), stdout="requeued c at its current node\n"
    )


def project_checks() -> None:
    local = {"slug": "test", "command": "old", "policy": "always"}
    effective = dict(local, source="link", overrides=True)
    collection = {"revision": 7, "local": [local], "effective": [effective]}
    path = "/api/projects/alpha/repository-links/backend/checks"
    for option in ("--repo", "--repository"):
        base = "project check"
        scope = f"{option} backend"
        get = Call("GET", path, 200, collection)
        check(f"{base} list alpha {scope}", get, stdout="checks  revision 7\ntest  always  link (override)  old\n")
        check(f"{base} get alpha test {scope}", get, stdout="test  always  link (override)  old\n")
        check(
            f"{base} add alpha test --command new {scope}",
            get,
            Call("POST", path, 201, collection, {"slug": "test", "command": "new", "policy": "always"}, "7"),
            stdout="check test added at revision 7\n",
        )
        check(
            f"{base} edit alpha test --command new --if-match 7 {scope}",
            get,
            Call("PUT", f"{path}/test", 200, collection, {"slug": "test", "command": "new", "policy": "always"}, "7"),
            stdout="check test edited at revision 7\n",
        )
        check(
            f"{base} remove alpha test {scope}",
            get,
            Call("DELETE", f"{path}/test", 200, collection, if_match="7"),
            stdout="check test removed at revision 7\n",
        )
        check(
            f"{base} add alpha test --command new --if-match 7 {scope}",
            Call("POST", path, 201, collection, {"slug": "test", "command": "new", "policy": "always"}, "7"),
            stdout="check test added at revision 7\n",
        )
        check(
            f"{base} remove alpha test --if-match 7 {scope}",
            Call("DELETE", f"{path}/test", 200, collection, if_match="7"),
            stdout="check test removed at revision 7\n",
        )
    check(
        "project check edit alpha test --repo backend --command new --if-match 6",
        Call("GET", path, 200, collection),
        code=1,
        stderr="Error: expected revision 6, found 7\ntip: reload the checks\n",
        reference=False,
    )
    check(
        "project check edit alpha test --repo backend --command new --if-match 7",
        Call("GET", path, 200, dict(collection, local=[])),
        code=1,
        stderr="Error: no local check named 'test'\ntip: use add to create a definition or override\n",
        reference=False,
    )


def forge_timing() -> None:
    forge: dict[str, Any] = {
        "forge_id": "f1",
        "slug": "ghe",
        "name": "GHE",
        "kind": "github",
        "api_base": "https://ghe.example/api/v3",
        "web_base": None,
        "web_origin": "https://ghe.example",
        "rate_reserve_watching_pct": None,
        "rate_reserve_sweeping_pct": None,
        "attempt_timeout_seconds": None,
        "retry_delays_seconds": None,
        "revision": 2,
        "created_at": "2025-01-01T00:00:00Z",
        "created_by": "u1",
        "created_by_name": None,
        "retired": False,
        "repositories": [],
        "work_sources": [],
        "offered": [],
        "landing_policies": [],
        "budgets": [],
    }
    shown = (
        "ghe  GHE  revision 2  enabled\nid f1  kind github\n"
        "api_base https://ghe.example/api/v3  web_base None  web_origin https://ghe.example\n"
        "attempt_timeout_seconds {}  retry_delays_seconds {}\n"
        "created 2025-01-01T00:00:00Z by u1\noffers -\n"
    )
    get = "GET", "/api/forges/ghe", 200
    check("forge get ghe", Call(*get, forge), stdout=shown.format("default (30)", "default (1,3)"))
    timed = dict(forge, attempt_timeout_seconds=12.5, retry_delays_seconds=[0.25, 2.0, 1234567.0])
    check("forge get ghe", Call(*get, timed), stdout=shown.format("12.5", "0.25,2,1.23457e+06"))
    check(
        "forge get ghe", Call(*get, dict(forge, retry_delays_seconds=[])), stdout=shown.format("default (30)", "none")
    )
    large = dict(forge, attempt_timeout_seconds=100000.0, retry_delays_seconds=[300000.0])
    check("forge get ghe", Call(*get, large), stdout=shown.format("100000", "300000"))
    check(
        "forge edit ghe --clear retry-delays --clear retry-delays",
        Call("PATCH", "/api/forges/ghe", 200, forge, {"retry_delays_seconds": None}),
        stdout="forge ghe is at revision 2\n",
    )
    check(
        "forge create ghe --kind github --api-base https://ghe.example/api/v3 --attempt-timeout ' 12.5' --retry-delays '1, 3'",
        Call(
            "POST",
            "/api/forges",
            201,
            forge,
            {
                "slug": "ghe",
                "name": None,
                "kind": "github",
                "api_base": "https://ghe.example/api/v3",
                "web_base": None,
                "rate_reserve_watching_pct": None,
                "rate_reserve_sweeping_pct": None,
                "attempt_timeout_seconds": 12.5,
                "retry_delays_seconds": [1.0, 3.0],
            },
        ),
        stdout="forge ghe created at revision 1 — id f1\n",
    )
    patch = "PATCH", "/api/forges/ghe", 200, forge
    check(
        "forge edit ghe --retry-delays NONE --clear attempt-timeout",
        Call(*patch, {"retry_delays_seconds": [], "attempt_timeout_seconds": None}),
        stdout="forge ghe is at revision 2\n",
    )
    check(
        "forge edit ghe --clear retry-delays --clear attempt-timeout",
        Call(*patch, {"retry_delays_seconds": None, "attempt_timeout_seconds": None}),
        stdout="forge ghe is at revision 2\n",
    )
    for args, error in (
        (
            "--attempt-timeout 5 --clear attempt-timeout",
            "--attempt-timeout and --clear attempt-timeout contradict each other",
        ),
        ("--retry-delays 1 --clear retry-delays", "--retry-delays and --clear retry-delays contradict each other"),
        ("--attempt-timeout soon", "Invalid value for '--attempt-timeout': 'soon' is not a valid float."),
        ("--attempt-timeout inf", "Invalid value for '--attempt-timeout': 'inf' is not a valid float."),
        ("--attempt-timeout 1_000", "Invalid value for '--attempt-timeout': '1_000' is not a valid float."),
        (
            "--retry-delays 1,nan",
            "Invalid value for '--retry-delays': '1,nan' is not 'none' or comma-separated seconds such as 1,3",
        ),
        (
            "--retry-delays 1,x",
            "Invalid value for '--retry-delays': '1,x' is not 'none' or comma-separated seconds such as 1,3",
        ),
        (
            "--retry-delays ''",
            "Invalid value for '--retry-delays': '' is not 'none' or comma-separated seconds such as 1,3",
        ),
        ("--clear name", "Invalid value for '--clear': 'name' is not one of 'attempt-timeout', 'retry-delays'."),
        ("--if-match 2", "nothing to change — give a field to set or --clear"),
    ):
        check(f"forge edit ghe {args}", code=2, stderr=f"Error: {error}\n")


if __name__ == "__main__":
    queue()
    submit()
    registry()
    host_order()
    direct_work()
    project_checks()
    forge_timing()
