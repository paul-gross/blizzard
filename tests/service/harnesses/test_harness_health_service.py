"""``probe_authentication()``'s health-probe seam, service tier — bound to
the mock fleet's real CLI binaries (``bzh:external-cli-fake-is-service-tier``). Neither
real CLI exposes a provider-authentication subcommand without spending a live turn, so
each probe combines a subprocess invocation with a credential-file read — these tests
prove it genuinely shells out to the real mock binary, not a pure filesystem stub."""

from __future__ import annotations

import json
from concurrent.futures import Executor
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.support.child_launch import CHILDREN, version_probe
from tests.support.mock_fleet import require_mock_fleet, require_opencode_cli_surface, service_gate
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.runner.harness.claude_code.adapter import ClaudeCodeAdapter
from winter_fleet.runner.harness.claude_code.health import ClaudeCodeHealthProbe
from winter_fleet.runner.harness.health_cache import HarnessHealthCache
from winter_fleet.runner.harness.internal.committed_corpus import CommittedCorpus
from winter_fleet.runner.harness.internal.process_launcher import ProcessLauncher
from winter_fleet.runner.harness.opencode.health import OpenCodeHealthProbe
from winter_fleet.runner.process.child_env import AllowlistedEnv
from winter_fleet.runner.process.internal.linux_process_probe import LinuxProcessProbe

pytestmark = [pytest.mark.service, service_gate]


def test_opencode_probe_authentication_shells_out_to_the_real_binary_and_reads_its_credential_file(
    tmp_path: Path,
) -> None:
    bin_dir = require_mock_fleet()
    mock_opencode = require_opencode_cli_surface(bin_dir)
    auth_path = tmp_path / "opencode" / "auth.json"

    probe = OpenCodeHealthProbe(
        str(mock_opencode), auth_path=auth_path, corpus=CommittedCorpus(), versions=version_probe()
    )
    assert probe.probe_authentication() is False  # the binary responds, but no credential file exists yet

    auth_path.parent.mkdir(parents=True, exist_ok=True)
    auth_path.write_text(json.dumps({"anthropic": {"type": "oauth"}}))
    assert probe.probe_authentication() is True

    unreachable = OpenCodeHealthProbe(
        str(tmp_path / "no-such-binary"), auth_path=auth_path, corpus=CommittedCorpus(), versions=version_probe()
    )
    assert unreachable.probe_authentication() is False  # a credential file alone is not enough


def test_claude_code_probe_authentication_shells_out_to_the_real_binary_and_reads_its_credentials(
    tmp_path: Path,
) -> None:
    bin_dir = require_mock_fleet()
    mock_claude_code = bin_dir / "mock-claude-code"
    credentials_path = tmp_path / ".credentials.json"

    probe = ClaudeCodeHealthProbe(
        str(mock_claude_code), credentials_path=str(credentials_path), versions=version_probe()
    )
    assert probe.probe_authentication() is False  # the binary responds, but no credentials file exists yet

    credentials_path.write_text(json.dumps({"claudeAiOauth": {"accessToken": "tok"}}))
    assert probe.probe_authentication() is True

    unreachable = ClaudeCodeHealthProbe(
        str(tmp_path / "no-such-binary"), credentials_path=str(credentials_path), versions=version_probe()
    )
    assert unreachable.probe_authentication() is False  # a credential file alone is not enough


def test_claude_code_probe_and_cache_read_available_against_the_real_mock_binary(
    tmp_path: Path, spawn_executor: Executor
) -> None:
    """``ClaudeCodeHealthProbe`` + ``HarnessHealthCache`` over the real ``mock-claude-code``
    binary: its ``--version`` answers the real observed shape, which the
    real normalizer and admitted range both accept with no corpus behind either."""
    bin_dir = require_mock_fleet()
    mock_claude_code = bin_dir / "mock-claude-code"
    credentials_path = tmp_path / ".credentials.json"
    credentials_path.write_text(json.dumps({"claudeAiOauth": {"accessToken": "tok"}}))

    probe = ClaudeCodeHealthProbe(
        str(mock_claude_code), credentials_path=str(credentials_path), versions=version_probe()
    )
    process = LinuxProcessProbe()
    adapter = ClaudeCodeAdapter(
        worker_env=AllowlistedEnv.of(()),
        binary=str(mock_claude_code),
        process=process,
        launcher=ProcessLauncher(process, executor=spawn_executor, children=CHILDREN),
        versions=version_probe(),
    )
    cache = HarnessHealthCache(
        corpus=CommittedCorpus(),
        clock=FixedClock(datetime(2026, 1, 1, tzinfo=UTC)),
        probes={"claude_code": probe},
        selftest_results=None,
    )

    result = cache.refresh("claude_code", adapter=adapter, observed_version=adapter.observe_version())

    assert result is not None
    assert result.available is True
    assert result.cause is None
    assert cache.displayed_version("claude_code") == "2.1.278"
