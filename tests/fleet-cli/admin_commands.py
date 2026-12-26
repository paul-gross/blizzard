"""Run with Python after cargo build -p winter-hub; --reference exercises the Python CLI."""

import base64
import hashlib
import json
import select
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from email.message import Message
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[2]
REFERENCE = "--reference" in sys.argv
if REFERENCE:
    sys.argv.remove("--reference")
CLI = [str(ROOT / "tests/fleet-cli/reference"), "hub"] if REFERENCE else [str(ROOT / "target/debug/winter-hub")]
# The native client leads an error with the shared lower-case form; the Python one capitalizes it.
ERROR = "Error: " if REFERENCE else "error: "
OTHER = {"https://other.invalid": "unrelated"}
PROJECT = {
    "project_id": "p",
    "slug": "demo",
    "name": "Café",
    "description": "",
    "color": "#123456",
    "revision": 2,
    "created_at": "now",
}
LINK: dict[str, object] = {
    "project_id": "p",
    "repository_id": "r",
    "slug": "web",
    "name": "Web",
    "linked": True,
    "revision": 4,
    "position": 0.000012345678,
    "base_branch": None,
    "effective_base_branch": "main",
    "check_slugs": [],
}


type Reply = tuple[int, object]
type Body = dict[str, object] | bytes | None


class AdminCommands(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.calls: list[tuple[str, str, Body, Message]] = []
        self.script: list[Reply] = []
        calls, script = self.calls, self.script

        class Peer(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                pass

            def respond(self) -> None:
                raw = self.rfile.read(int(self.headers.get("content-length", 0)))
                body = json.loads(raw) if raw and self.headers.get_content_type() == "application/json" else raw or None
                calls.append((self.command, self.path, body, self.headers))
                status, reply = script.pop(0) if script else (500, None)
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(reply).encode())

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = respond

        server = HTTPServer(("127.0.0.1", 0), Peer)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.base = f"http://127.0.0.1:{server.server_port}"
        self.env = {
            "HOME": tmp.name,
            "XDG_CONFIG_HOME": tmp.name,
            "LANG": "C.UTF-8",
            "PATH": "/usr/bin:/bin",
            "BZ_HUB_URL": self.base,
            "BZ_HUB_TENANT": "ambient",
        }
        darwin = sys.platform == "darwin"
        config = self.home / "Library/Application Support" if darwin else self.home
        self.state = config if darwin else self.home / ".local/state"
        self.sessions = self.state / "winter/fleet/sessions.json"
        self.config_sessions = config / "winter/fleet/sessions.json"
        self.legacy_sessions = config / "blizzard/sessions.json"
        self.sessions.parent.mkdir(parents=True)
        self.sessions.write_text(json.dumps({**OTHER, self.base + "/": "previous"}))

    def invoke(self, args: str, *replies: Reply, stdin: str = "", code: int = 0) -> subprocess.CompletedProcess[str]:
        self.calls.clear()
        self.script.extend(replies)
        p = subprocess.run(
            [*CLI, *args.split()], cwd=self.home, env=self.env, input=stdin, capture_output=True, text=True, timeout=20
        )
        self.assertEqual(p.returncode, code, (args, p.stdout, p.stderr))
        if not code:
            self.assertEqual(p.stderr, "")
        self.assertEqual(len(self.calls), len(replies), (args, self.calls))
        for _, path, _, headers in self.calls:
            if path == "/api/auth/cli/token":
                self.assertIsNone(headers.get("Authorization"))
            if path.startswith("/api/admin/") or path.startswith("/api/auth/"):
                self.assertIsNone(headers.get("X-Winter-Tenant"))
        return p

    def write(self, method: str, path: str, body: Body, revision: str | None = None) -> None:
        call = self.calls[-1]
        self.assertEqual(call[:3], (method, path, body))
        self.assertEqual(call[3]["X-Winter-Door"], "cli")
        self.assertEqual(call[3]["If-Match"], revision)

    def test_login_logout(self):
        for variable in ("WH_URL", "BZ_HUB_URL"):
            with self.subTest(variable=variable):
                self.login_logout(variable)

    def login_logout(self, variable: str) -> None:
        self.env.pop("WH_URL", None)
        self.env.pop("BZ_HUB_URL", None)
        self.env[variable] = self.base.replace("http:", "HTTP:") + "/"
        key = self.env[variable].rstrip("/")
        self.sessions.write_text(json.dumps({**OTHER, key + "/": "previous"}))
        p = self.invoke("login --paste", (200, {"token": "replacement"}), stdin="opaque\n")
        self.assertNotIn("replacement", p.stdout)
        url = p.stdout.splitlines()[0].split()[-1]
        self.assertTrue(url.lower().startswith(self.base + "/api/auth/authorize?"))
        query = parse_qs(urlsplit(url).query)
        method, path, body, _ = self.calls[0]
        self.assertEqual((method, path), ("POST", "/api/auth/cli/token"))
        assert isinstance(body, dict)
        verifier = body.pop("code_verifier")
        assert isinstance(verifier, str)
        self.assertEqual(body, {"code": "opaque", "redirect_uri": "urn:ietf:wg:oauth:2.0:oob"})
        self.assertEqual(query["redirect_uri"], [body["redirect_uri"]])
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        self.assertEqual(query["code_challenge"], [challenge])
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.assertEqual(json.loads(self.sessions.read_text()), {**OTHER, key: "replacement"})
        self.assertEqual(stat.S_IMODE(self.sessions.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.sessions.parent.stat().st_mode), 0o700)
        if sys.platform != "darwin":
            self.assertFalse((self.home / "winter").exists())
            self.assertFalse((self.home / "blizzard").exists())
        self.invoke("logout", (503, {}))
        self.assertEqual(self.calls[0][:3], ("POST", "/api/auth/logout", None))
        self.assertEqual(self.calls[0][3]["Authorization"], "Bearer replacement")
        self.assertEqual(json.loads(self.sessions.read_text()), OTHER)

    def test_an_old_session_file_is_read_until_the_state_one_is_written(self):
        olds = [self.legacy_sessions] if sys.platform == "darwin" else [self.config_sessions, self.legacy_sessions]
        for old in olds:
            with self.subTest(old=str(old.relative_to(self.home))):
                self.old_session_file_is_read_until_the_state_one_is_written(old)

    def old_session_file_is_read_until_the_state_one_is_written(self, old: Path) -> None:
        self.sessions.unlink(missing_ok=True)
        for f in (self.config_sessions, self.legacy_sessions):
            f.unlink(missing_ok=True)
        old.parent.mkdir(parents=True, exist_ok=True)
        legacy = json.dumps({**OTHER, self.base + "/": "previous"})
        old.write_text(legacy)
        for variable in ("WH_URL", "BZ_HUB_URL"):
            with self.subTest(variable=variable):
                self.env.pop("WH_URL", None)
                self.env.pop("BZ_HUB_URL", None)
                self.env[variable] = self.base
                self.invoke("project list", (200, {"projects": []}))
                self.assertEqual(self.calls[0][3]["Authorization"], "Bearer previous")
        self.invoke("login --paste", (200, {"token": "replacement"}), stdin="opaque\n")
        self.assertEqual(json.loads(self.sessions.read_text()), {**OTHER, self.base: "replacement"})
        self.assertEqual(stat.S_IMODE(self.sessions.stat().st_mode), 0o600)
        self.assertEqual(old.read_text(), legacy)
        self.invoke("project list", (200, {"projects": []}))
        self.assertEqual(self.calls[0][3]["Authorization"], "Bearer replacement")
        self.invoke("logout", (200, {}))
        self.invoke("project list", (200, {"projects": []}))
        self.assertIsNone(self.calls[0][3].get("Authorization"))
        self.assertEqual(old.read_text(), legacy)

    @unittest.skipIf(sys.platform == "darwin", "XDG state home is Linux behavior")
    def test_an_absolute_state_home_is_honored_and_a_relative_one_falls_back(self):
        for value, state in (("relative/state", self.state), (str(self.home / "xdg-state"), self.home / "xdg-state")):
            with self.subTest(XDG_STATE_HOME=value):
                self.env["XDG_STATE_HOME"] = value
                self.invoke("login --paste", (200, {"token": value}), stdin="opaque\n")
                written = json.loads((state / "winter/fleet/sessions.json").read_text())
                self.assertEqual(written[self.base], value)
        self.assertFalse((self.home / "relative").exists())

    def test_conflicting_hub_urls_refuse_before_any_request(self):
        before = self.sessions.read_bytes()
        self.env["WH_URL"] = "http://127.0.0.1:9"
        p = self.invoke(f"login --paste --hub-url {self.base}", stdin="opaque\n", code=1)
        joint = "; " if REFERENCE else "\ntip: "
        self.assertEqual(p.stderr, f"{ERROR}WH_URL and BZ_HUB_URL are both set and disagree{joint}set only WH_URL\n")
        self.assertEqual(before, self.sessions.read_bytes())

    def test_callback_state_mismatch(self):
        before = self.sessions.read_bytes()
        with subprocess.Popen(
            [*CLI, "login", "--no-browser"],
            cwd=self.home,
            env={**self.env, "PYTHONUNBUFFERED": "1"},
            stdout=subprocess.PIPE,  # drained-pipe: this spawn reads its own stdout
            stderr=subprocess.PIPE,
            text=True,
        ) as p:
            try:
                assert p.stdout is not None
                self.assertTrue(select.select([p.stdout], [], [], 10)[0])
                line: str = p.stdout.readline()
                query = parse_qs(urlsplit(line.split()[-1]).query)
                callback = urlsplit(query["redirect_uri"][0])
                self.assertEqual(callback.hostname, "127.0.0.1")
                conn = HTTPConnection("127.0.0.1", callback.port, timeout=5)
                self.addCleanup(conn.close)
                conn.request("GET", callback.path + "?state=wrong&code=opaque")
                with conn.getresponse() as response:
                    self.assertEqual(response.status, 200)
                _, err = p.communicate(timeout=5)
                self.assertEqual(p.returncode, 1)
                self.assertEqual(err, f"{ERROR}login failed: state mismatch\n")
            finally:
                if p.poll() is None:
                    p.kill()
        self.assertEqual(self.calls, [])
        self.assertEqual(before, self.sessions.read_bytes())

    @unittest.skipIf(REFERENCE, "Rust strips URL fragments for HTTP requests")
    def test_original_session_key(self):
        key = self.base + "#profile"
        option = f"--hub-url {key}/"
        self.invoke(f"login --paste {option}", (200, {"token": "new"}), stdin="opaque\n")
        self.assertEqual(json.loads(self.sessions.read_text()), {**OTHER, self.base: "previous", key: "new"})
        self.invoke(f"project list {option}", (200, {"projects": []}))
        self.assertEqual(self.calls[0][3]["Authorization"], "Bearer new")
        self.invoke(f"logout {option}", (503, {}))
        self.assertEqual(self.calls[0][3]["Authorization"], "Bearer new")
        self.assertEqual(json.loads(self.sessions.read_text()), {**OTHER, self.base: "previous"})

    def test_failed_login_preserves_sessions(self):
        before = self.sessions.read_bytes()
        for status, reply, message in [
            (401, {"detail": "grant refused"}, f"{ERROR}login failed: grant refused\n"),
            (400, {"type": None, "detail": "grant refused"}, f"{ERROR}login failed: grant refused\n"),
            (400, {}, f"{ERROR}login failed: POST /auth/cli/token: HTTP 400\n"),
            (
                400,
                {"type": "urn:blizzard:problem:cli-token-refused", "detail": "private"},
                "rejected the login exchange",
            ),
            (
                404,
                {"type": "urn:blizzard:problem:idp-disabled", "title": "IdP disabled", "detail": "IdP is off"},
                f"{ERROR}login failed: IdP is off\n",
            ),
            (502, {}, f"{ERROR}login failed: POST /auth/cli/token: HTTP 502\n"),
            (200, {"token": ["private"]}, "1 validation error"),
            (200, {"token": ""}, "carried no token"),
        ]:
            p = self.invoke("login --paste", (status, reply), stdin="opaque\n", code=1)
            self.assertIn(message, p.stderr)
            self.assertNotIn("private", p.stdout + p.stderr)
            self.assertEqual(before, self.sessions.read_bytes())
        self.assertEqual(self.invoke("login --paste", code=1).stderr, "Aborted!\n")

    def test_project_links(self):
        sources = [{"project_id": "p", "name": "hub", "linked": True, "built_in": True, "slug": None, "revision": None}]
        replies = [(200, PROJECT), (200, {"source_links": sources}), (200, {"repository_links": [LINK]})]
        p = self.invoke("project get demo --json --tenant selected", *replies)
        self.assertEqual(p.stdout, json.dumps(dict(PROJECT, source_links=sources, repository_links=[LINK])) + "\n")
        self.assertEqual(
            [c[1] for c in self.calls], ["/api/projects/demo" + s for s in ("", "/source-links", "/repository-links")]
        )
        for _, _, _, headers in self.calls:
            self.assertEqual(headers["X-Winter-Tenant"], "selected")
            self.assertEqual(headers["Authorization"], "Bearer previous")
        p = self.invoke("project get demo", *replies)
        self.assertIn(
            "sources hub (built in)\nrepositories, in landing order:\n  web  1.23457e-05  branch main (inherited)\n",
            p.stdout,
        )
        self.invoke("project base demo web --inherit --if-match 3", (200, LINK))
        self.write("PATCH", "/api/projects/demo/repository-links/web", {"base_branch": None}, "3")

    def test_project_create(self):
        p = self.invoke("project create demo", (201, PROJECT))
        self.write("POST", "/api/projects", {"slug": "demo", "description": ""})
        self.assertEqual(p.stdout, "project demo created at revision 1 — id p\n")

    def test_tenant(self):
        tenant = {
            "tenant_id": "t",
            "name": "Team",
            "created_at": "now",
            "created_by": "u",
            "state": "open",
            "closed_at": None,
        }
        p = self.invoke("tenant create Team --admin u", (201, tenant))
        self.write("POST", "/api/admin/tenants", {"name": "Team", "admin_user_id": "u"})
        self.assertEqual(p.stdout, "created tenant t  Team — u is its admin\n")
        p = self.invoke("tenant delete t", stdin="no\n", code=1)
        self.assertEqual(p.stdout, "delete tenant t and every row it holds? this cannot be undone [y/N]: ")
        self.assertEqual(p.stderr, "Aborted!\n")
        p = self.invoke("tenant delete t --yes", (202, {"tenant_id": "t", "state": "deleting", "rows_removed": None}))
        self.assertIn("tenant t is closed and its deletion is underway", p.stdout)
        p = self.invoke("tenant delete t --yes --json", (410, {"type": "urn:blizzard:problem:tenant-deleted"}))
        self.assertEqual(self.calls[0][:3], ("DELETE", "/api/admin/tenants/t", None))
        self.assertEqual(p.stdout, json.dumps({"tenant_id": "t", "state": "deleted", "rows_removed": None}) + "\n")
        if not REFERENCE:
            p = self.invoke("tenant delete t --yes --json", (410, {"detail": "unknown refusal"}), code=1)
            self.assertEqual(p.stderr, f"{ERROR}unknown refusal\n")

    def test_settings(self):
        current = {
            "default_urgency": {"urgency_id": "u", "slug": "low"},
            "revision": 6,
            "updated_at": "now",
            "updated_by": "u",
        }
        updated = dict(current, default_urgency={"urgency_id": "v", "slug": "high"}, revision=7)
        p = self.invoke("settings set default_urgency high --json", (200, current), (200, updated))
        self.write("PATCH", "/api/settings", {"default_urgency": "high"}, "6")
        self.assertEqual(p.stdout, '{"key": "default_urgency", "value": "high"}\n')
        row = {
            "key": "a.b",
            "value": ["é", "x"],
            "source": "entry",
            "lifetime": "pass",
            "default": None,
            "revision": 9,
            "written_at": "now",
            "written_by": "u",
        }
        view = {"revision": 9, "settings": [row]}
        p = self.invoke('admin settings set a.b ["é","x"]', (200, view), (200, view))
        self.write("PATCH", "/api/admin/settings", {"set": {"a.b": row["value"]}, "unset": []}, "9")
        self.assertEqual(p.stdout, 'a.b = ["\\u00e9", "x"]  (entry, pass)\n')
        p = self.invoke("admin settings get a.b --json", (200, view))
        self.assertEqual(p.stdout, json.dumps(row) + "\n")
        p = self.invoke("admin settings set a.b 2026-01-01", code=1)
        self.assertIn("contains a TOML date", p.stderr)

    def test_default_graph_setting(self):
        current = {
            "default_urgency": {"urgency_id": "u", "slug": "low"},
            "revision": 6,
            "updated_at": "now",
            "updated_by": "u",
            "default_graph": "default",
        }
        named = dict(current, default_graph="front-door", revision=7)
        p = self.invoke("settings set default_graph front-door", (200, current), (200, named), (200, []))
        self.assertEqual(self.calls.pop()[:2], ("GET", "/api/graphs"))
        self.write("PATCH", "/api/settings", {"default_graph": "front-door"}, "6")
        self.assertTrue(p.stdout.startswith("default_graph front-door\nno graph is named front-door yet"), p.stdout)
        p = self.invoke("settings unset default_graph", (200, named), (200, dict(current, revision=8)), (200, []))
        self.assertEqual(self.calls.pop()[:2], ("GET", "/api/graphs"))
        self.write("PATCH", "/api/settings", {"default_graph": None}, "7")
        self.assertTrue(p.stdout.startswith("default_graph default\n"), p.stdout)
        p = self.invoke("settings unset default_graph --json", (200, named), (200, dict(current, revision=8)))
        self.assertEqual(p.stdout, '{"key": "default_graph", "value": "default"}\n')

    def test_settings_from_a_hub_without_default_graph(self):
        older = {
            "default_urgency": {"urgency_id": "u", "slug": "low"},
            "revision": 6,
            "updated_at": "now",
            "updated_by": "u",
        }
        p = self.invoke("settings get", (200, older))
        self.assertIn("default_urgency low\ndefault_graph -\n", p.stdout)
        p = self.invoke("settings get default_graph", (200, older))
        self.assertEqual(p.stdout, "default_graph -\n")

    def test_apply(self):
        doc = b"[a]\nb = [1, 2]\n"
        (self.home / "input.toml").write_bytes(doc)
        reply: Reply = (200, {"dry_run": True, "outcomes": [], "apply_id": None})
        self.invoke("admin settings apply input.toml --dry-run", reply)
        self.assertEqual(self.calls[0][:3], ("POST", "/api/admin/settings/apply?dry_run=true", {"a": {"b": [1, 2]}}))
        self.invoke("config apply input.toml --dry-run", reply)
        self.assertEqual(self.calls[0][:3], ("POST", "/api/config/apply?dry_run=true", doc))
        self.assertEqual(self.calls[0][3]["Content-Type"], "application/toml")
        problem = {
            "type": "urn:blizzard:problem:config-document-invalid",
            "detail": [{"loc": ["body", "repositories", 1, "slug"], "msg": "missing", "line": 5, "column": 3}],
        }
        p = self.invoke("config apply input.toml", (422, problem), code=1)
        self.assertEqual(p.stderr, f"{ERROR}repositories.1.slug: missing (line 5, column 3)\n")

    def test_config_export_version(self):
        p = self.invoke("config export --format json", (200, {"version": 3}))
        self.assertEqual(self.calls[0][:3], ("GET", "/api/config/export/complete?version=3", None))
        self.assertEqual(json.loads(p.stdout), {"version": 3})
        p = self.invoke("config export --version 2", (400, {"detail": "unsupported version"}), code=1)
        self.assertEqual(self.calls[0][:3], ("GET", "/api/config/export/complete?version=2", None))
        self.assertIn("unsupported version", p.stderr)

    def test_config_export_falls_back_only_for_missing_route(self):
        missing: Reply = (404, {"detail": "Not Found"})
        paths = [f"/api/config/export{route}?version=3" for route in ("/complete", "/full", "")]
        for older in (1, 2):
            self.invoke("config export", *[missing] * older, (200, {"version": 3}))
            self.assertEqual([c[1] for c in self.calls], paths[: older + 1])
        for problem in ({"type": "urn:blizzard:problem:unknown"}, {"detail": {"code": "unknown"}}):
            self.invoke("config export", (404, problem), code=1)
            self.assertEqual(len(self.calls), 1)

    def test_admin_json_duplicate_keys(self):
        path = self.home / "input.json"
        for document in ['{"key":1,"key":2}', r'{"group":{"items":[{"key":null,"k\u0065y":true}]}}']:
            path.write_text(document)
            p = self.invoke("admin settings apply input.json", code=1)
            self.assertIn("input.json: duplicate key 'key'", p.stderr)
        valid = {"items": [{"key": [True, -1, 2, 0.5, None]}, {"key": "é"}]}
        path.write_text(json.dumps(valid))
        self.invoke("admin settings apply input.json", (200, {"dry_run": False, "outcomes": [], "apply_id": "id"}))
        self.assertEqual(self.calls[0][:3], ("POST", "/api/admin/settings/apply", valid))

    def test_credential_report(self):
        op = {"operation": "access", "outcome": "refused", "detail": "denied", "diagnostic": None}
        use = {"kind": "repository", "id": "r", "slug": "web", "operations": [op], "reached": True}
        report = {
            "credential": "demo",
            "binding": "github.token",
            "variant": None,
            "variant_contradicted": False,
            "mint": None,
            "granted_permissions": None,
            "uses": [use],
            "unreached_reason": None,
            "not_evaluated": "no writes",
        }
        p = self.invoke("credential check demo --repo web --repo api --source bugs", (200, report), code=1)
        self.assertEqual(
            self.calls[0][:3],
            ("POST", "/api/credentials/demo/checks", {"repositories": ["web", "api"], "work_sources": ["bugs"]}),
        )
        self.assertEqual(
            p.stdout, "credential demo  github.token\nrepository web  r\n  access  refused  denied\nno writes\n"
        )
        self.assertEqual(p.stderr, "")

    def test_secret(self):
        metadata: dict[str, object] = {
            "name": "test",
            "revision": 2,
            "created_at": "then",
            "replaced_at": "now",
            "replaced_by": "u",
            "replaced_by_name": None,
            "retired": False,
            "retirable": True,
            "references": [],
        }
        reply = metadata if REFERENCE else dict(metadata, value="sensitive")
        p = self.invoke("secret set test --json", (200, reply), stdin="sensitive\r\n")
        self.write("PUT", "/api/secrets/test/value", {"value": "sensitive"})
        self.assertEqual(p.stdout, json.dumps(metadata) + "\n")
        p = self.invoke("secret set test", stdin="\n", code=1)
        self.assertIn("refusing an empty secret value", p.stderr)


if __name__ == "__main__":
    unittest.main()
