"""Subprocess adapter for the check-runner seam (package-private) — the reference
:class:`~winter_fleet.runner.lifecycle.judgement.check_runner.ICheckRunner` binding, running a node's authored
``checks:`` command in a leased worktree under a timeout and capturing a bounded output tail.

The child env is the allowlist's tool profile (``bzh:worker-env-allowlist``), so a daemon credential is absent by
construction; the check leads its own group (``bzh:runner-child-launch``), so a timeout kills every descendant."""

from __future__ import annotations

from dataclasses import dataclass

from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.roles import domain_model
from winter_fleet.runner.lifecycle.judgement.check_runner import CheckOutcome, ICheckRunner
from winter_fleet.runner.process.child_env import IToolProfile
from winter_fleet.runner.process.child_processes import IChildProcesses, ShellCommand

_log = get_logger("winter_fleet.runner.checks")


@domain_model
@dataclass(frozen=True)
class CheckOutput:
    """A check's combined stdout+stderr, plus whatever ``note`` the caller appends to it."""

    text: str

    @classmethod
    def of(cls, stdout: str, stderr: str, *, note: str = "") -> CheckOutput:
        return cls(stdout + stderr + note)

    def tail(self, max_chars: int) -> str:
        """The last ``max_chars`` characters — evidence, not the full log — prefixed with an elision
        marker when truncated so a reader sees the output was clipped."""
        if len(self.text) <= max_chars:
            return self.text
        return "…(output truncated)…\n" + self.text[-max_chars:]


class SubprocessCheckRunner:
    """Run a node's ``checks:`` command in a leased worktree, via the shell."""

    def __init__(self, *, children: IChildProcesses, env: IToolProfile, tail_chars: int) -> None:
        self._children = children
        self._env = env
        self._tail_chars = tail_chars

    def run(self, command: str, cwd: str, timeout: int) -> CheckOutcome:
        # A check is an authored shell string (`mise run lint`), not an argv.
        result = self._children.run(ShellCommand(command), cwd=cwd, env=self._env.current(), timeout=timeout)
        if result.timed_out:
            # A timeout is a red check, never a raise — a hung check cannot wedge the tick.
            captured = CheckOutput.of(result.stdout, result.stderr, note=f"\n[timed out after {timeout}s]")
            _log.warning("check timed out", command=command, cwd=cwd, timeout=timeout)
            return CheckOutcome(passed=False, output_tail=captured.tail(self._tail_chars))
        passed = result.exit_code == 0
        if not passed:
            _log.info("check failed", command=command, cwd=cwd, returncode=result.exit_code)
        return CheckOutcome(
            passed=passed, output_tail=CheckOutput.of(result.stdout, result.stderr).tail(self._tail_chars)
        )


_check_runner_conforms: type[ICheckRunner] = SubprocessCheckRunner
