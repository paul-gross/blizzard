"""Run after cargo build -p winter-hub. Secret writes must not print reflected stdin."""

import json
import unittest

import admin_commands

SECRET = 'synthetic-"private"-value'
PROBLEM = "urn:blizzard:problem:"


class SecretRefusals(unittest.TestCase):
    def setUp(self):
        self.peer = admin_commands.AdminCommands()
        self.addCleanup(self.peer.doCleanups)
        self.peer.setUp()

    def refused(self, verb: str, problem: object, value: str = SECRET) -> str:
        result = self.peer.invoke(f"secret {verb} demo --json", (409, problem), stdin=value + "\r\n", code=1)
        self.assertEqual(result.stdout, "")
        self.assertNotIn("private", result.stderr)
        self.assertTrue(result.stderr.startswith("Error: "))
        return result.stderr

    def test_echoed_stdin(self):
        for verb in ("create", "set"):
            for problem in (
                {"detail": f"invalid: {SECRET}"},
                {"detail": {"message": f"invalid: {SECRET}"}},
                {"title": SECRET},
                {"detail": [{"loc": ["body", "value"], "msg": json.dumps(SECRET)}]},
                {
                    "type": PROBLEM + "project-required",
                    "detail": {"projects": [{"project_id": "p", "slug": "example", "name": SECRET}]},
                },
            ):
                with self.subTest(verb=verb, problem=problem):
                    self.refused(verb, problem)
            self.refused(verb, {"detail": SECRET}, "header\n" + SECRET)

    def test_only_the_matching_type_selects_recovery(self):
        for verb, kind, hint in (
            ("create", "secret-already-exists", "replace it with `secret set`"),
            ("set", "secret-not-found", "create it with `secret create`"),
        ):
            with self.subTest(verb=verb):
                self.assertIn(hint, self.refused(verb, {"type": PROBLEM + kind, "detail": SECRET}))
                self.assertEqual(self.refused(verb, {"detail": kind}), f"Error: {kind}\n")


if __name__ == "__main__":
    unittest.main()
