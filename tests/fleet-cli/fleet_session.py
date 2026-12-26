"""Run after cargo build -p winter-hub. Which credential a session the fleet launched sends, on a machine someone
signed in on."""

import ctypes
import json
import os
import sys
import unittest
from collections.abc import Generator
from contextlib import contextmanager, nullcontext
from pathlib import Path

import admin_commands
from admin_commands import Reply
from refusals import arguments

TOKEN = "wfw_synthetic"
NO_ACCESS = "error: this step has no access to the hub\n"
SIGN_IN: Reply = (401, {"type": "urn:blizzard:problem:authentication-required", "detail": "sign in"})
PROJECTS: Reply = (200, {"projects": []})
IN_OPEN = 0x20


@contextmanager
def opens(*directories: Path) -> Generator[list[str]]:
    """Collects the name of every file opened in ``directories`` while the block runs."""
    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.inotify_init1(os.O_NONBLOCK)
    assert fd >= 0, os.strerror(ctypes.get_errno())
    seen: list[str] = []
    try:
        for directory in directories:
            assert libc.inotify_add_watch(fd, os.fsencode(directory), IN_OPEN) >= 0, directory
        yield seen
        try:
            events = os.read(fd, 65536)
        except BlockingIOError:
            events = b""
        while events:
            length = int.from_bytes(events[12:16], sys.byteorder)
            seen.append(events[16 : 16 + length].rstrip(b"\0").decode())
            events = events[16 + length :]
    finally:
        os.close(fd)


class FleetSession(unittest.TestCase):
    def setUp(self):
        self.peer = admin_commands.AdminCommands()
        self.addCleanup(self.peer.doCleanups)
        self.peer.setUp()
        self.stores = (self.peer.sessions, self.peer.config_sessions, self.peer.legacy_sessions)
        for store in self.stores:
            store.parent.mkdir(parents=True, exist_ok=True)
            store.write_text(json.dumps({self.peer.base: "previous"}))
        self.stored = [store.read_bytes() for store in self.stores]
        for name in ("BZ_HUB_URL", "BZ_HUB_TENANT"):
            del self.peer.env[name]
        self.peer.env.update(WR_FLEET="1", WH_URL=self.peer.base, WH_TENANT="mine")

    def sent(self) -> list[tuple[str | None, str | None]]:
        return [(headers["Authorization"], headers["X-Winter-Tenant"]) for *_, headers in self.peer.calls]

    def test_sentinel_refuses_every_local_path_before_opening_it(self):
        self.peer.env.update(WH_SENTINEL="1", WH_CALL_ID="call_test", WH_TOKEN=TOKEN)
        catalog = json.loads((admin_commands.ROOT / "projects/hub-cli/commands.json").read_text())["commands"]
        folder = self.peer.home / "private"
        folder.mkdir()
        for name in ("input.yaml", "icon.png"):
            (folder / name).write_text("private")
        watch = opens(folder) if sys.platform == "linux" else nullcontext([])
        with watch as seen:
            for command, meta in catalog.items():
                for param in meta["params"]:
                    if param.get("kind") != "file":
                        continue
                    with self.subTest(command=command, key=param["key"]):
                        args = arguments("hub", command, meta)
                        if not param.get("required"):
                            args.extend(["--" + param["key"], "icon.png"])
                        index = 0 if param.get("argument") else args.index("--" + param["key"]) + 1
                        args[index] = "private/icon.png" if param["key"] == "icon" else "private/input.yaml"
                        result = self.peer.invoke(" ".join([command, *args]), code=1)
                        self.assertIn("a sentinel cannot use a local file", result.stderr)
            self.peer.invoke("item create --title t --body-file=private/input.yaml --body-file -", code=1)
        self.assertEqual(seen, [])

    def test_sentinel_alone_closes_the_store_and_pins_the_target(self):
        del self.peer.env["WR_FLEET"]
        self.peer.env.update(WH_SENTINEL="", WH_CALL_ID="call_test")
        folders = {store.parent for store in self.stores}
        with opens(*folders) if sys.platform == "linux" else nullcontext([]) as seen:
            for command in (
                "login",
                "logout",
                "context topics",
                "project list --tenant=mine",
                f"project list --hub-url {self.peer.base}",
            ):
                self.assertIn("sentinel", self.peer.invoke(command, code=1).stderr)
            for command in ("whoami", "key", "connection", "project list --as-key k"):
                self.peer.invoke(command, code=2)
            self.peer.invoke("project list", PROJECTS)
            self.assertEqual(self.sent(), [(None, "mine")])
        self.assertEqual(seen, [])

    def test_call_id_is_sentinel_only_and_stdin_is_the_body(self):
        self.peer.env.update(WH_CALL_ID="call_test", WH_TOKEN=TOKEN)
        self.peer.invoke("project list", PROJECTS)
        self.assertIsNone(self.peer.calls[0][-1]["X-Winter-Call"])
        self.peer.env["WH_SENTINEL"] = "1"
        for command, field in (
            ("item create --title t --body-file - --project alpha", "body"),
            ("graph mint -", "definition_yaml"),
        ):
            self.peer.invoke(command, SIGN_IN, stdin="from stdin\n", code=1)
            _, _, body, headers = self.peer.calls[0]
            assert isinstance(body, dict)
            self.assertEqual(body[field], "from stdin\n")
            self.assertEqual(headers["X-Winter-Call"], "call_test")
            self.assertEqual(headers["Authorization"], f"Bearer {TOKEN}")

    def test_sentinel_applies_yaml_from_stdin_without_opening_a_file_named_dash(self):
        self.peer.env.update(WH_SENTINEL="1", WH_CALL_ID="call_test", WH_TOKEN=TOKEN)
        (self.peer.home / "-").write_text("private")
        reply: Reply = (200, {"dry_run": True, "outcomes": [], "apply_id": None})
        for command, expected in (("config apply", b"a: 1\n"), ("admin settings apply", {"a": 1})):
            self.peer.invoke(f"{command} - --dry-run", reply, stdin="a: 1\n")
            self.assertEqual(self.peer.calls[0][2], expected)
            self.assertEqual(self.peer.calls[0][3]["X-Winter-Call"], "call_test")

    def test_sentinel_diagnostic_request_keeps_the_call_id(self):
        self.peer.env.update(WH_SENTINEL="1", WH_TOKEN=TOKEN)
        self.assertIn("WH_CALL_ID", self.peer.invoke("project list", code=1).stderr)
        self.peer.env["WH_CALL_ID"] = "call_test"
        refusal = (403, {"type": "urn:blizzard:problem:tenant-required"})
        self.peer.invoke("project list", refusal, SIGN_IN, code=1)
        self.assertEqual([headers["X-Winter-Call"] for *_, headers in self.peer.calls], ["call_test"] * 2)

    @unittest.skipIf(sys.platform == "darwin", "inotify is Linux's")
    def test_only_an_ordinary_machine_opens_the_store(self):
        folders = {store.parent for store in self.stores}
        for token in (None, TOKEN):
            with self.subTest(token=token):
                if token:
                    self.peer.env["WH_TOKEN"] = token
                with opens(*folders) as seen:
                    self.peer.invoke("project list", PROJECTS)
                    self.peer.invoke("chunk requeue c", SIGN_IN, code=1)
                    self.peer.invoke("rotate-signing-key", (204, None))
                    self.peer.invoke("login --paste", code=1)
                    self.peer.invoke("logout", code=1)
                self.assertEqual(seen, [])
        del self.peer.env["WR_FLEET"]
        with opens(*folders) as seen:
            self.peer.invoke("project list", PROJECTS)
        self.assertIn("sessions.json", seen)
        self.assertEqual(self.sent(), [("Bearer previous", "mine")])

    def test_without_a_token_no_credential_is_sent(self):
        for token in (None, ""):
            with self.subTest(token=token):
                if token is not None:
                    self.peer.env["WH_TOKEN"] = token
                self.peer.invoke("project list", PROJECTS)
                self.assertEqual(self.sent(), [(None, "mine")])
        self.peer.env["WH_URL"] = "http://127.0.0.1:9"
        self.peer.invoke(f"project list --hub-url {self.peer.base} --tenant other", PROJECTS)
        self.assertEqual(self.sent(), [(None, "other")])

    def test_a_token_is_the_only_credential_sent(self):
        self.peer.env["WH_TOKEN"] = TOKEN
        for options in ("", " --tenant mine", f" --hub-url {self.peer.base}/ --tenant mine"):
            with self.subTest(options=options):
                self.peer.invoke("project list" + options, PROJECTS)
                self.assertEqual(self.sent(), [(f"Bearer {TOKEN}", "mine")])
        self.peer.invoke("tenant list", (200, []))
        self.assertEqual(self.sent(), [(f"Bearer {TOKEN}", None)])

    def test_an_empty_tenant_option_does_not_leave_the_tokens_tenant(self):
        self.peer.env["WH_TOKEN"] = TOKEN
        self.peer.invoke("project list --tenant=", PROJECTS)
        self.assertEqual(self.sent(), [(f"Bearer {TOKEN}", "mine")])

    def test_requeue_answers_by_whether_the_hub_wants_a_sign_in(self):
        for token in (None, TOKEN):
            with self.subTest(token=token):
                if token:
                    self.peer.env["WH_TOKEN"] = token
                for refusal in (SIGN_IN, (401, {"detail": "denied"})):
                    p = self.peer.invoke("chunk requeue c", refusal, code=1)
                    self.assertEqual((p.stdout, p.stderr), ("", NO_ACCESS))
                p = self.peer.invoke("chunk requeue c", (202, None))
                self.assertEqual(p.stdout, "requeued c at its current node\n")
        p = self.peer.invoke("chunk requeue c", (403, {"detail": "not yours"}), code=1)
        self.assertEqual(p.stderr, "error: not yours\n")
        del self.peer.env["WR_FLEET"]
        p = self.peer.invoke("chunk requeue c", SIGN_IN, code=1)
        self.assertEqual(p.stderr, "error: not authenticated\ntip: run `winter hub login`\n")

    def test_an_option_naming_another_hub_or_tenant_is_refused_before_any_call(self):
        self.peer.env["WH_TOKEN"] = TOKEN
        for option, variable in (("--hub-url http://127.0.0.1:9", "WH_URL"), ("--tenant other", "WH_TENANT")):
            for unset in (False, True):
                with self.subTest(option=option, unset=unset):
                    held = self.peer.env[variable]
                    if unset:
                        del self.peer.env[variable]
                    p = self.peer.invoke(f"project list {option}", code=2)
                    self.peer.env[variable] = held
                    self.assertIn(f"'{option.split()[0]}' names something other than {variable}", p.stderr)
                    self.assertNotIn(TOKEN, p.stderr)

    def test_an_unusable_token_or_one_for_no_hub_is_never_sent(self):
        self.peer.env["WH_TOKEN"] = "two words"
        p = self.peer.invoke("project list", code=1)
        self.assertEqual(p.stderr, "error: WH_TOKEN does not hold a usable token\n")
        self.peer.env["WH_TOKEN"] = TOKEN
        del self.peer.env["WH_URL"]
        p = self.peer.invoke("project list", code=1)
        self.assertEqual(p.stderr, "error: WH_TOKEN is set without WH_URL, the hub it is for\n")

    def test_login_and_logout_refuse_and_leave_the_store_alone(self):
        for token in (None, TOKEN):
            for command in ("login --paste", "login --no-browser", "logout", "logout --hub-url http://127.0.0.1:9"):
                with self.subTest(token=token, command=command):
                    if token:
                        self.peer.env["WH_TOKEN"] = token
                    p = self.peer.invoke(command, code=1)
                    self.assertEqual(
                        (p.stdout, p.stderr), ("", "error: a fleet session cannot sign in or out of a hub\n")
                    )
        self.assertEqual([store.read_bytes() for store in self.stores], self.stored)

    def test_a_token_outside_a_fleet_session_is_ignored(self):
        del self.peer.env["WR_FLEET"]
        self.peer.env["WH_TOKEN"] = TOKEN
        self.peer.invoke("project list --tenant other", PROJECTS)
        self.assertEqual(self.sent(), [("Bearer previous", "other")])


if __name__ == "__main__":
    unittest.main()
