"""The selftest's seven checks — deterministic orchestration (``bzh:deterministic-shell``)
over the harness and scratch-git seams (``bzh:pluggable-seams``).

Every op runs against one throwaway scratch repo the ``IScratchGit`` seam mints and
tears down — no chunk, lease, environment binding, or hub call is ever on this path.
"""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass, replace

from winter_fleet.foundation.clock import IMonotonicClock
from winter_fleet.foundation.node_steps import Executor, JudgedBy, SessionMode
from winter_fleet.foundation.roles import collaborator
from winter_fleet.runner.environments.provider import AcquiredEnvironment
from winter_fleet.runner.harness.adapter import (
    IHarnessSelfTestSeam,
    WorkerHandle,
    WorkerPreamble,
    declared_identity_timeout_seconds,
)
from winter_fleet.runner.lifecycle.judgement.elicitation_files import IElicitationReplyReader
from winter_fleet.runner.node_steps.envelope import Choice, Envelope, EnvelopeNode
from winter_fleet.runner.process.probe import IProcessProbe
from winter_fleet.runner.selftest.model import (
    AUTOMATED_RESUME,
    RESUME_COMMAND,
    SPAWN_SESSION_ID,
    TRANSCRIPT_READABILITY,
    USAGE_PARSING,
    VERDICT_ELICITATION,
    SelfTestCheck,
    commit_verdict,
    judge_verdict,
    resume_command_verdict,
    resume_verdict,
    skipped_after_failed_spawn,
    spawn_exit_verdict,
    spawn_identity_verdict,
)
from winter_fleet.runner.selftest.scratch_git import IScratchGit

# The exit-is-done poll budget: bounded so a hung adapter fails the check.
_EXIT_TIMEOUT_SECONDS = 30.0
_EXIT_POLL_INTERVAL_SECONDS = 0.05

# The automated-resume reap budget: bounded so a probe that never confirms the kill
# took cannot itself wedge the canary — a reap timeout still reports the check's result.
_REAP_TIMEOUT_SECONDS = 5.0

_TRIVIAL_TASK_PROMPT = (
    "This is Winter Fleet's runner selftest, the adapter-drift canary. Create a file named "
    "SELFTEST.txt containing the single line 'ok', then run `git add SELFTEST.txt` and "
    '`git commit -m "selftest: trivial edit"`. Do nothing else and end your turn.'
)
_JUDGEMENT_PROMPT = (
    "Assess whether the selftest task committed SELFTEST.txt. Reply with "
    "<Choice>pass</Choice> if it did, else <Choice>fail</Choice>."
)
_RESUME_MESSAGE = "selftest: automated follow-up resume — no action needed, just acknowledge."
#: Shared between `Resume` (which writes it) and `UsageParsing` (which reads it back).
_RESUME_STDOUT_FILENAME = ".selftest-resume-stdout"


@dataclass(frozen=True)
class Worker:
    """A spawned selftest process, bounded on both waits so neither can wedge the canary."""

    process: IProcessProbe
    pid: int
    monotonic_clock: IMonotonicClock

    def wait_for_exit(self, start_time: str) -> bool:
        deadline = self.monotonic_clock.monotonic() + _EXIT_TIMEOUT_SECONDS
        while self.monotonic_clock.monotonic() < deadline:
            if not self.process.is_alive(self.pid, start_time):
                return True
            self.monotonic_clock.sleep(_EXIT_POLL_INTERVAL_SECONDS)
        return not self.process.is_alive(self.pid, start_time)

    def reap(self) -> None:
        start_time = self.process.start_time(self.pid)
        self.process.kill(self.pid)
        if start_time is None:  # already gone
            return
        deadline = self.monotonic_clock.monotonic() + _REAP_TIMEOUT_SECONDS
        while self.monotonic_clock.monotonic() < deadline and self.process.is_alive(self.pid, start_time):
            self.monotonic_clock.sleep(_EXIT_POLL_INTERVAL_SECONDS)


@dataclass(frozen=True)
class Scratch:
    """The throwaway repo a run is performed against, the seams its checks drive it
    through, and the session id they drive it under."""

    adapter: IHarnessSelfTestSeam
    scratch_git: IScratchGit
    process: IProcessProbe
    monotonic_clock: IMonotonicClock
    elicitation_replies: IElicitationReplyReader
    workdir: str
    session_id: str


@dataclass(frozen=True)
class Check:
    """One adapter-drift check, reported as exactly one pass/fail result."""

    scratch: Scratch

    def run(self) -> SelfTestCheck:
        raise NotImplementedError


@collaborator
@dataclass(frozen=True)
class Spawn:
    """The gate check: it alone yields the handle the rest are driven from, so it is built
    rather than run, and a ``None`` handle skips them."""

    result: SelfTestCheck
    handle: WorkerHandle | None

    @classmethod
    def of(cls, scratch: Scratch) -> Spawn:
        try:
            pending = scratch.adapter.spawn(
                cls._envelope(),
                cls._preamble(scratch.workdir),
                session_hint=scratch.session_id,
                session_settings=scratch.adapter.launch_settings(),
            )
            pending.confirm_durable()  # no durable record here to threaten — disarm now
            handle = pending.await_identity(declared_identity_timeout_seconds())
        except Exception as exc:  # the adapter is untrusted external-CLI surface
            return cls(SelfTestCheck(SPAWN_SESSION_ID, False, f"spawn raised: {exc}"), None)
        refusal = spawn_identity_verdict(
            handle.session_id, scratch.session_id, honors_hint=scratch.adapter.honors_session_hint()
        )
        if refusal is not None:
            return cls(refusal, handle)
        exited = Worker(scratch.process, handle.pid, scratch.monotonic_clock).wait_for_exit(handle.process_start_time)
        verdict = spawn_exit_verdict(
            handle.pid, handle.session_id, exited=exited, exit_timeout_seconds=_EXIT_TIMEOUT_SECONDS
        )
        return cls(verdict, handle)

    @staticmethod
    def _preamble(workdir: str) -> WorkerPreamble:
        return WorkerPreamble(
            environments=[AcquiredEnvironment(environment_id="selftest", workdir=workdir)],
            lease_id="selftest",
            local_api_url="",
            # Never the bare `""` default: OpenCode's spawn needs a real path to learn its session id from.
            stdout_path=os.path.join(workdir, ".selftest-spawn-stdout"),
        )

    @staticmethod
    def _envelope() -> Envelope:
        node = EnvelopeNode(
            node_id="nd_selftest",
            node_name="selftest",
            executor=Executor.RUNNER,
            session=SessionMode.FRESH,
            judged_by=JudgedBy.WORKER,
            retries_max=0,
            produces=[],
            choices=[Choice(name="pass", description="the trivial task succeeded")],
        )
        return Envelope(
            chunk_id="ch_selftest",
            graph_id="gr_selftest",
            epoch=1,
            node=node,
            prompt=_TRIVIAL_TASK_PROMPT,
            judgement_prompt=None,
        )


class Commit(Check):
    def run(self) -> SelfTestCheck:
        return commit_verdict(self.scratch.scratch_git.commit_count(self.scratch.workdir))


class Judge(Check):
    def run(self) -> SelfTestCheck:
        scratch = self.scratch
        output_path = os.path.join(scratch.workdir, ".selftest-judge-output")
        try:
            handle = scratch.adapter.judge(
                scratch.workdir,
                scratch.session_id,
                _JUDGEMENT_PROMPT,
                output_path,
                session_settings=scratch.adapter.launch_settings(),
            )
        except Exception as exc:
            return SelfTestCheck(VERDICT_ELICITATION, False, f"judge raised: {exc}")
        handle.confirm_durable()  # no durable record here to threaten — disarm now
        # The detached launch/collect shape: the canary waits out the same
        # bounded poll `end_to_end_edit_commit` uses, then reads the reply back itself.
        exited = Worker(scratch.process, handle.pid, scratch.monotonic_clock).wait_for_exit(handle.process_start_time)
        choice = scratch.adapter.parse_verdict(scratch.elicitation_replies.read(output_path)) if exited else None
        return judge_verdict(exited=exited, choice=choice)


class Resume(Check):
    def run(self) -> SelfTestCheck:
        scratch = self.scratch
        try:
            # Never the bare `""` default: it would inherit the daemon's own stdout.
            stdout_path = os.path.join(scratch.workdir, _RESUME_STDOUT_FILENAME)
            resumed = scratch.adapter.resume_with_message(
                scratch.workdir,
                scratch.session_id,
                _RESUME_MESSAGE,
                stdout_path=stdout_path,
                session_settings=scratch.adapter.launch_settings(),
            )
        except Exception as exc:
            return SelfTestCheck(AUTOMATED_RESUME, False, f"resume_with_message raised: {exc}")
        resumed.confirm_durable()  # no durable record here to threaten — disarm now
        verdict = resume_verdict(resumed.pid, scratch.session_id)
        if not verdict.passed:
            return verdict
        worker = Worker(scratch.process, resumed.pid, scratch.monotonic_clock)
        # Bounded wait first so a fast-finishing resume flushes its stdout before it is reaped.
        worker.wait_for_exit(resumed.process_start_time)
        # Reaped here so no live process outlives the scratch dir it is cwd'd into
        # (tests/component/runner/test_selftest.py).
        worker.reap()
        return verdict


class ResumeCommand(Check):
    def run(self) -> SelfTestCheck:
        scratch = self.scratch
        try:
            command = scratch.adapter.resume_command(scratch.workdir, scratch.session_id)
        except Exception as exc:
            return SelfTestCheck(RESUME_COMMAND, False, f"resume_command raised: {exc}")
        return resume_command_verdict(command, scratch.session_id, scratch.workdir)


class UsageParsing(Check):
    """Whether ``parse_usage`` can be handed the resume check's captured stdout without
    raising. A missing usage envelope is a legitimate answer here (a canary
    harness may never emit real provider usage), so this only asserts the parse path stays
    exception-free — not that a sample was actually found."""

    def run(self) -> SelfTestCheck:
        scratch = self.scratch
        stdout_path = os.path.join(scratch.workdir, _RESUME_STDOUT_FILENAME)
        output = scratch.elicitation_replies.read(stdout_path)
        try:
            sample = scratch.adapter.parse_usage(output, "resume", model=None)
        except Exception as exc:
            return SelfTestCheck(USAGE_PARSING, False, f"parse_usage raised: {exc}")
        detail = (
            f"parsed a usage sample ({sample.input_tokens} in / {sample.output_tokens} out)"
            if sample is not None
            else "no usage envelope in the resume output — parse_usage's own documented answer for one, not a fault"
        )
        return SelfTestCheck(USAGE_PARSING, True, detail)


class TranscriptReadability(Check):
    """Whether the adapter's transcript source can be queried without raising. An absent
    transcript passes; only an exception fails."""

    def run(self) -> SelfTestCheck:
        scratch = self.scratch
        source = scratch.adapter.transcript_source()
        try:
            lines = source.read_raw_lines(scratch.session_id, spawn_cwd=scratch.workdir)
            position = source.tail_position(scratch.session_id, spawn_cwd=scratch.workdir)
        except Exception as exc:
            return SelfTestCheck(TRANSCRIPT_READABILITY, False, f"transcript source raised: {exc}")
        detail = f"read {len(lines)} raw line(s); tail position {position!r}"
        return SelfTestCheck(TRANSCRIPT_READABILITY, True, detail)


@dataclass(frozen=True)
class SelfTest:
    """The seven adapter-drift checks against a single throwaway scratch repo."""

    adapter: IHarnessSelfTestSeam
    scratch_git: IScratchGit
    process: IProcessProbe
    monotonic_clock: IMonotonicClock
    elicitation_replies: IElicitationReplyReader

    def run(self) -> list[SelfTestCheck]:
        with self.scratch_git.new_scratch_repo() as repo:
            scratch = Scratch(
                adapter=self.adapter,
                scratch_git=self.scratch_git,
                process=self.process,
                monotonic_clock=self.monotonic_clock,
                elicitation_replies=self.elicitation_replies,
                workdir=repo.workdir,
                session_id=f"selftest-{uuid.uuid4().hex[:12]}",
            )
            spawn = Spawn.of(scratch)
            checks = [spawn.result]
            if spawn.handle is None:
                return checks + skipped_after_failed_spawn()

            # The id the adapter actually returned, which a failed gate check may leave
            # differing from the pre-assigned one.
            spawned = replace(scratch, session_id=spawn.handle.session_id)
            checks.append(Commit(spawned).run())
            checks.append(Judge(spawned).run())
            checks.append(Resume(spawned).run())
            checks.append(ResumeCommand(spawned).run())
            checks.append(UsageParsing(spawned).run())
            checks.append(TranscriptReadability(spawned).run())
            return checks
