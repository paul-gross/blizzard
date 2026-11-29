"""A daemon-client invocation, in a fresh interpreter, loads its own command graph and no daemon, store or provider."""

from __future__ import annotations

import pytest

from tests.support.loaded_modules import loaded_after_running, within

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
    ["settings", "apply", __file__ + ".missing"],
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

_AREAS = {"blizzard.cli.wiring", "blizzard.runner.cli.daemon_wiring"}
#: What ``takeover`` loads beyond a daemon client: process wiring, and the runner carrier's and launcher's adapters.
_TAKEOVER_WIRING = {"blizzard.runner.process.wiring"}
_TAKEOVER_ADAPTERS = {
    "blizzard.runner.harness.internal",
    "blizzard.runner.harness.internal.version_probe",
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


def _arguments(verb: list[str]) -> list[str]:
    # ``apply`` reads its FILE before reaching anything, so it needs one that exists.
    if verb[:2] == ["settings", "apply"]:
        verb = [*verb[:2], __file__]
    return ["runner", *verb, *_NOWHERE]


@pytest.mark.parametrize("verb", _VERBS, ids=lambda verb: " ".join(verb[:2]))
def test_a_daemon_client_verb_loads_no_daemon_stack_and_no_other_areas_wiring(verb: list[str]) -> None:
    loaded = loaded_after_running(_arguments(verb))

    assert within(loaded, _FORBIDDEN) == []
    assert "blizzard.runner.cli.daemon_command" in loaded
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
