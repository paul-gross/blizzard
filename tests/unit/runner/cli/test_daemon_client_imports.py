"""A daemon-client invocation, in a fresh interpreter, loads its own command graph and no daemon, store or provider."""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from tests.support.loaded_modules import within

_NOWHERE = ["--dir", "/nonexistent-blizzard-test-runner"]

_VERBS = [
    ["status"],
    ["pause"],
    ["start"],
    ["clear-floor", "--subscription", "plan"],
    ["takeover", "chunk"],
    ["requeue", "chunk"],
    ["selftest", "claude-code"],
    ["settings", "get"],
    ["settings", "set", "key", "1"],
    ["settings", "unset", "key"],
    ["settings", "changes"],
    ["settings", "apply", __file__],  # FILE is read before anything is reached, so it exists
    ["settings", "export"],
    ["traces", "status"],
    ["traces", "replay", "--since", "2026-01-01T00:00:00Z", "--until", "2026-01-02T00:00:00Z"],
    ["transcript", "list", "chunk"],
    ["transcript", "get", "chunk", "segment"],
]

_FORBIDDEN = (
    "fastapi",
    "sqlalchemy",
    "blizzard.runner.api",
    "blizzard.runner.app",
    "blizzard.runner.store",
    "blizzard.runner.composition",
    "blizzard.runner.host_root",
    "blizzard.runner.loop_wiring",
    "blizzard.runner.runtime",
    "blizzard.runner.cli.runtime",
)

#: The local command family and the areas only its verbs compose, and the host command root.
_LOCAL_ONLY = (
    "blizzard.runner.cli.local_command",
    "blizzard.runner.subscriptions.wiring",
    "blizzard.runner.harness.opencode.compatibility.wiring",
    "blizzard.runner.cli.host_command_root",
)

_AREAS = {"blizzard.cli.wiring", "blizzard.runner.cli.daemon_wiring"}
#: What ``takeover`` loads beyond a daemon client: process wiring, and the launcher's adapter.
_TAKEOVER_WIRING = {"blizzard.runner.process.wiring"}
_TAKEOVER_ADAPTERS = {
    "blizzard.runner.process.internal",
    "blizzard.runner.process.internal.subprocess_child_processes",
}
#: The container's own translation, which every command graph is built through.
_REGISTRY_INTERNAL = "blizzard.foundation.registry.internal"


def _wiring_modules(loaded: set[str]) -> set[str]:
    return {m for m in loaded if m.startswith("blizzard.") and m.rpartition(".")[2].endswith("wiring")}


def _adapters(loaded: set[str]) -> set[str]:
    adapters = {m for m in loaded if m.startswith("blizzard.") and "internal" in m.split(".")}
    return adapters - set(within(adapters, (_REGISTRY_INTERNAL,)))


def _run(argv: list[str]) -> tuple[list[str], set[str]]:
    """The command graphs a ``blizzard`` invocation built, and the modules it left loaded, in a fresh interpreter."""
    code = """
import json, sys
from click.testing import CliRunner
from blizzard.cli import command_root
from blizzard.cli.main import blizzard

builds = []
original = command_root.build_container
def build(*args, **kwargs):
    builds.append(kwargs.get("owner"))
    return original(*args, **kwargs)
command_root.build_container = build
CliRunner().invoke(blizzard, json.loads(sys.argv[1]))
print(json.dumps({"builds": builds, "modules": sorted(sys.modules)}))
"""
    result = subprocess.run([sys.executable, "-c", code, json.dumps(argv)], capture_output=True, text=True, check=True)
    answer = json.loads(result.stdout)
    return answer["builds"], set(answer["modules"])


@pytest.mark.parametrize("verb", _VERBS, ids=lambda verb: " ".join(verb[:2]))
def test_a_daemon_client_verb_loads_no_daemon_stack_and_no_other_areas_wiring(verb: list[str]) -> None:
    builds, loaded = _run(["runner", *verb, *_NOWHERE])

    assert len(builds) == 1, builds
    assert within(loaded, _FORBIDDEN) == []
    assert within(loaded, _LOCAL_ONLY) == []
    takeover = verb[0] == "takeover"
    assert _wiring_modules(loaded) - _AREAS - (_TAKEOVER_WIRING if takeover else set()) == set()
    assert _adapters(loaded) == (_TAKEOVER_ADAPTERS if takeover else set())
    assert ("blizzard.runner.cli.children" in loaded) is takeover
    assert "blizzard.runner.cli.transcript_local" not in loaded


def test_the_boundary_catches_a_planted_store_and_wiring_import() -> None:
    loaded = {"blizzard.runner.store.internal.db", "blizzard.runner.cli.wiring", f"{_REGISTRY_INTERNAL}.translation"}
    assert within(loaded, _FORBIDDEN) == ["blizzard.runner.store.internal.db"]
    assert _adapters(loaded) == {"blizzard.runner.store.internal.db"}
    assert _wiring_modules(loaded) - _AREAS == {"blizzard.runner.cli.wiring"}
