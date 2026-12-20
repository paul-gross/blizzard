"""Pinning tests for comment-defended runner-harness decisions.

Unit tier, alongside ``tests/unit/runner/harness/claude_code/test_adapter.py``'s coverage of the same
adapter: each test here pins a decision whose only defence was prose.
"""

from __future__ import annotations

from concurrent.futures import Executor

import pytest

from tests.support.child_launch import CHILDREN, version_probe
from tests.support.runner_fakes import FakeProbe
from winter_fleet.runner.harness.claude_code import adapter as adapter_module
from winter_fleet.runner.harness.claude_code.adapter import ClaudeCodeAdapter
from winter_fleet.runner.harness.internal.process_launcher import ProcessLauncher
from winter_fleet.runner.process.child_env import AllowlistedEnv


def test_an_unmapped_tier_alias_never_substitutes_downward(
    monkeypatch: pytest.MonkeyPatch, spawn_executor: Executor
) -> None:
    """Tier aliases are unordered roles, not an ordered scale: an unmapped
    entry is unresolvable, not substituted with the next tier down."""
    monkeypatch.setattr(adapter_module, "_BUILTIN_TIERS", {"blizzard:advanced": "opus", "blizzard:basic": "sonnet"})
    probe = FakeProbe()
    adapter = ClaudeCodeAdapter(
        worker_env=AllowlistedEnv.of(()),
        binary="claude",
        model="claude-opus-5",
        process=probe,
        launcher=ProcessLauncher(probe, executor=spawn_executor, children=CHILDREN),
        versions=version_probe(),
    )

    assert adapter.resolve_model(["blizzard:frontier"]) == "claude-opus-5"
    # …and an author who wants a fallback writes one into the list.
    assert adapter.resolve_model(["blizzard:frontier", "blizzard:basic"]) == "sonnet"
