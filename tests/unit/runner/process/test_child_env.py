"""``src/winter_fleet/runner/process/child_env.py`` — the one runner-spawned-child env builder (unit).

``bzh:worker-env-allowlist``: never a full ``os.environ`` copy, and the ``PATH``
composition ``[worker] path_prepend`` adds."""

from __future__ import annotations

import pytest

from winter_fleet.runner.harness.harness_shared import env_file_text
from winter_fleet.runner.process.child_env import AllowlistedEnv


def test_empty_prepend_leaves_the_daemons_path_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    assert AllowlistedEnv.of(()).variables["PATH"] == "/usr/bin:/bin"


def test_prepend_leads_the_daemons_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    env = AllowlistedEnv.of((), path_prepend=("/opt/mise/shims",)).variables
    assert env["PATH"] == "/opt/mise/shims:/usr/bin:/bin"


def test_prepend_with_no_daemon_path_is_the_prepend_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PATH", raising=False)
    env = AllowlistedEnv.of((), path_prepend=("/opt/mise/shims",)).variables
    assert env["PATH"] == "/opt/mise/shims"


def test_a_daemon_path_entry_equal_to_a_prepended_one_is_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "/opt/mise/shims:/usr/bin:/bin")
    env = AllowlistedEnv.of((), path_prepend=("/opt/mise/shims",)).variables
    assert env["PATH"] == "/opt/mise/shims:/usr/bin:/bin"


def test_several_prepend_entries_stay_in_listed_order_deduped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "/usr/bin")
    env = AllowlistedEnv.of((), path_prepend=("/a", "/b", "/a")).variables
    assert env["PATH"] == "/a:/b:/usr/bin"


def test_a_worker_env_defaults_claude_code_shell_to_bash() -> None:
    assert AllowlistedEnv.of(()).worker({}, env_file_text()).variables["CLAUDE_CODE_SHELL"] == "/bin/bash"


def test_a_worker_env_carries_the_configured_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SHELL", "/usr/bin/zsh")
    variables = AllowlistedEnv.of((), shell="/usr/bin/fish").worker({"BLIZZARD_X": "1"}, env_file_text()).variables
    assert variables["CLAUDE_CODE_SHELL"] == "/usr/bin/fish"
    assert "SHELL" not in variables


def test_the_tool_profile_carries_no_worker_shell() -> None:
    assert "CLAUDE_CODE_SHELL" not in AllowlistedEnv.of(()).tool().variables


def test_sentinel_filters_every_worker_source_and_never_admits_hub_or_server_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class File:
        def read(self, path: str) -> str:
            return "FILE_ONLY=excluded\nPROVIDER=file\nLOGIN=file\nREGION=file"

    secrets = (
        "WH_TOKEN",
        "WR_HUB_TOKEN_ONE",
        "BZ_HUB_TOKEN_ONE",
        "WR_HOST_TOKEN",
        "WR_LEASE_TOKEN",
        "WR_SENTINEL_SOCKET",
        "WR_SENTINEL_SECRET",
    )
    for name in (*secrets, "LOGIN", "REGION", "PASSED_ONLY", "CONFIG_DIR"):
        monkeypatch.setenv(name, "daemon")
    profile = AllowlistedEnv.of(
        (*secrets, "LOGIN", "REGION", "PASSED_ONLY", "CONFIG_DIR"),
        values={"LOGIN": "inline", "INLINE_ONLY": "excluded"},
        env_file="/worker.env",
    )
    session = profile.sentinel(
        File(), sign_in_env=("LOGIN", "CONFIG_DIR"), sentinel_env=("PROVIDER", "REGION", *secrets)
    )
    assert session.variables == {
        **AllowlistedEnv.of(()).variables,
        "LOGIN": "inline",
        "CONFIG_DIR": "daemon",
        "REGION": "file",
        "PROVIDER": "file",
    }
