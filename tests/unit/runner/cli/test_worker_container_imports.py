"""A worker invocation builds its own command graph without pulling in the runner daemon."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import Any

import pytest

from tests.support.loaded_modules import within

_WORKERS = [
    ["heartbeat"],
    ["session-end"],
    ["ask", "question"],
    ["attach", "--name", "answer"],
    ["work-items", "chunk"],
    ["pm-items", "chunk"],
    ["chunk", "history"],
    ["chunk", "asks"],
    ["chunk", "notes"],
    ["artifact", "list"],
    ["artifact", "get", "answer", "--content"],
    ["artifact", "create", "--name", "answer"],
    ["artifact", "staged"],
    ["artifact", "commit", "--repo", "repo", "--branch", "branch", "--commit", "a" * 40],
    ["garden", "findings"],
    ["garden", "proposals"],
    ["finding", "list"],
    ["finding", "get", "finding"],
    ["scope", "list"],
    *[
        ["analytics", group, verb, "--since", "2026-01-01T00:00:00Z"]
        for group, verb in (
            ("counts", "files"),
            ("counts", "skills"),
            ("counts", "agent-types"),
            ("counts", "nodes"),
            ("spend", "nodes"),
            ("spend", "graphs"),
        )
    ],
    ["opencode", "drive", "--request", "/nonexistent-blizzard-test-request"],
]

#: Daemon-client verbs, which build their own graph without a worker registration.
_DAEMON_CLIENTS = [
    ["settings", "get", "--dir", "/nonexistent-blizzard-test-runner"],
    ["transcript", "list", "chunk", "--dir", "/nonexistent-blizzard-test-runner"],
]

_FORBIDDEN = (
    "winter_fleet.runner.app",
    "winter_fleet.runner.composition",
    "winter_fleet.runner.runtime",
    "winter_fleet.runner.host_root",
    "winter_fleet.runner.store",
    "winter_fleet.runner.cli.runtime",
    "winter_fleet.runner.cli.daemon",
    "winter_fleet.runner.environments.internal",
)


#: The local command family and the areas only its verbs compose, and the host command root.
_LOCAL_ONLY = (
    "winter_fleet.runner.cli.local_command",
    "winter_fleet.runner.subscriptions.wiring",
    "winter_fleet.runner.harness.opencode.compatibility.wiring",
    "winter_fleet.runner.cli.host_command_root",
)


def _forbidden(modules: list[str]) -> list[str]:
    return sorted(m for m in modules if any(m == prefix or m.startswith(prefix + ".") for prefix in _FORBIDDEN))


def _invoke(arguments: list[str], *, environ: dict[str, str] | None = None) -> dict[str, Any]:
    # Wrap the actual build, not merely command discovery or --help. Each subprocess has its own import cache.
    code = """
import json, sys
from click.testing import CliRunner
from winter_fleet.cli import command_root
from winter_fleet.cli.main import blizzard

builds = []
original = command_root.build_container
def build(*args, **kwargs):
    builds.append(kwargs.get("owner"))
    return original(*args, **kwargs)
command_root.build_container = build
result = CliRunner().invoke(blizzard, ["runner", *json.loads(sys.argv[1])])
print(json.dumps({"builds": builds, "modules": sorted(sys.modules), "output": result.output,
                  "exception": repr(result.exception), "exit_code": result.exit_code}))
"""
    env = {
        **os.environ,
        "BLIZZARD_LEASE_ID": "",
        "BLIZZARD_RUNNER_URL": "",
        "BLIZZARD_TRACEPARENT": "",
        "BLIZZARD_ELICITATION": "",
        **(environ or {}),
    }
    result = subprocess.run(
        [sys.executable, "-c", code, json.dumps(arguments)], capture_output=True, text=True, check=True, env=env
    )
    return json.loads(result.stdout)


@pytest.mark.parametrize("arguments", _WORKERS, ids=lambda args: " ".join(args[:2]))
def test_worker_invocation_constructs_its_graph_without_daemon_imports(arguments: list[str]) -> None:
    result = _invoke(arguments)
    assert result["builds"], result
    assert result["exception"] in ("None", "SystemExit(1)"), result
    assert ("cannot read the drive request" if arguments[:2] == ["opencode", "drive"] else "no BLIZZARD_") in result[
        "output"
    ], result
    assert not _forbidden(result["modules"]), result
    assert within(set(result["modules"]), _LOCAL_ONLY) == [], result
    wiring = {m for m in result["modules"] if m.startswith("winter_fleet.") and m.endswith(".wiring")}
    allowed = {"winter_fleet.cli.wiring", "winter_fleet.runner.cli.wiring"}
    if arguments[:2] == ["opencode", "drive"]:
        allowed.add("winter_fleet.runner.harness.opencode_v2.wiring")
    assert "winter_fleet.runner.cli.wiring" in wiring
    assert wiring <= allowed, result
    if arguments[:2] != ["opencode", "drive"]:
        assert "winter_fleet.runner.harness.opencode_v2.transport" not in result["modules"], result
    else:
        assert "winter_fleet.runner.cli.opencode" not in result["modules"], result


@pytest.mark.parametrize("arguments", _DAEMON_CLIENTS, ids=lambda args: " ".join(args[:2]))
def test_daemon_client_leaf_builds_its_graph_without_worker_registrations(arguments: list[str]) -> None:
    result = _invoke(arguments)
    assert result["builds"], result
    assert "winter_fleet.runner.cli.wiring" not in result["modules"], result
    assert within(set(result["modules"]), _LOCAL_ONLY) == [], result


def test_import_boundary_catches_a_planted_daemon_import() -> None:
    assert _forbidden(["winter_fleet.runner.cli.worker", "winter_fleet.runner.store.internal.db"]) == [
        "winter_fleet.runner.store.internal.db"
    ]
