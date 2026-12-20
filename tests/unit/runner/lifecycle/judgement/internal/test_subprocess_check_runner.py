"""The subprocess check-runner adapter (unit tier).

Real subprocesses prove the reference ``ICheckRunner`` binding: exit 0 is a pass,
non-zero is a red check, a timeout is a red check (never a raise), output is captured
as a bounded tail, and the child env is the allowlist's tool profile."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.support.child_launch import CHILDREN
from winter_fleet.foundation.runner_token_names import hub_token_variable
from winter_fleet.runner.lifecycle.judgement.internal.subprocess_check_runner import SubprocessCheckRunner
from winter_fleet.runner.process.child_env import AllowlistedEnv


def _runner(env: AllowlistedEnv | None = None, *, tail_chars: int = 4000) -> SubprocessCheckRunner:
    return SubprocessCheckRunner(children=CHILDREN, env=(env or AllowlistedEnv.of(())).tool(), tail_chars=tail_chars)


def test_the_evidence_keeps_the_configured_number_of_trailing_characters() -> None:
    outcome = _runner(tail_chars=10).run("printf 'head-'; printf '0123456789'", cwd=".", timeout=30)
    assert outcome.output_tail == "…(output truncated)…\n0123456789"


def test_output_within_the_configured_length_is_kept_whole() -> None:
    outcome = _runner(tail_chars=10).run("printf '0123456789'", cwd=".", timeout=30)
    assert outcome.output_tail == "0123456789"


def test_a_zero_exit_is_a_pass_and_captures_output() -> None:
    outcome = _runner().run("echo hello", cwd=".", timeout=30)
    assert outcome.passed is True
    assert "hello" in outcome.output_tail


def test_a_nonzero_exit_is_a_red_check() -> None:
    outcome = _runner().run("echo boom >&2; exit 3", cwd=".", timeout=30)
    assert outcome.passed is False
    assert "boom" in outcome.output_tail  # stderr is captured in the tail too


def test_a_timeout_is_a_red_check_not_a_raise() -> None:
    outcome = _runner().run("sleep 5", cwd=".", timeout=1)
    assert outcome.passed is False
    assert "timed out" in outcome.output_tail


def test_runs_in_the_given_cwd(tmp_path: Path) -> None:
    (tmp_path / "marker.txt").write_text("x")
    outcome = _runner().run("ls marker.txt", cwd=str(tmp_path), timeout=30)
    assert outcome.passed is True
    assert "marker.txt" in outcome.output_tail


def test_the_child_env_excludes_daemon_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    """A daemon credential in the runner's own environment must not reach a check
    subprocess (``bzh:worker-env-allowlist``) — the allowlist omits it by construction."""
    variable = hub_token_variable("r-check")
    monkeypatch.setenv(variable, "super-secret")
    outcome = _runner().run(f"echo token=[${{{variable}:-absent}}]", cwd=".", timeout=30)
    assert outcome.passed is True
    assert "token=[absent]" in outcome.output_tail


def test_an_operator_passthrough_var_reaches_the_child(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MY_TOOLCHAIN_QUIRK", "on")
    runner = _runner(AllowlistedEnv.of(("MY_TOOLCHAIN_QUIRK",)))
    outcome = runner.run("echo quirk=[${MY_TOOLCHAIN_QUIRK:-absent}]", cwd=".", timeout=30)
    assert "quirk=[on]" in outcome.output_tail


def test_a_path_prepend_entry_leads_the_childs_path() -> None:
    runner = _runner(AllowlistedEnv.of((), path_prepend=("/opt/mise/shims",)))
    outcome = runner.run("echo path=[$PATH]", cwd=".", timeout=30)
    assert outcome.passed is True
    assert "path=[/opt/mise/shims:" in outcome.output_tail


def test_the_output_tail_is_bounded() -> None:
    # Emit far more than the tail ceiling; the tail is clipped with an elision marker.
    outcome = _runner().run("for i in $(seq 1 5000); do echo linexxxxxx$i; done", cwd=".", timeout=30)
    assert outcome.passed is True
    assert len(outcome.output_tail) < 5000
    assert "output truncated" in outcome.output_tail
    # The last line survives (it is the tail), an early one does not.
    assert "linexxxxxx5000" in outcome.output_tail
    assert "linexxxxxx1\n" not in outcome.output_tail
