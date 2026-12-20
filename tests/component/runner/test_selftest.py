"""``blizzard runner selftest`` — the adapter-drift canary.

The job resource is exercised over a real app against a fake harness binary mimicking
``mock-claude-code``'s CLI surface. The CLI verb runs against a real daemon over its
unix socket: pass exits 0, fail (a broken binary) exits non-zero, an unknown harness
name 422s. Two component tests cover must-not-hang and reaping the resume pid."""

from __future__ import annotations

import stat
import threading
import time
from collections.abc import Generator, Sequence
from concurrent.futures import Executor
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx2
import pytest
import uvicorn
from click.testing import CliRunner
from fastapi.testclient import TestClient

from tests.support.child_launch import CHILDREN, tool_env, version_probe
from tests.support.config_inputs import create_runner_app
from tests.support.harness_sections import sections
from tests.support.host_files import load_runner_config
from tests.support.runner_client import runner_client
from tests.support.runner_fakes import NO_TRACING
from tests.support.runner_init_fakes import init_runner
from tests.support.selftest_probes import FixedPidAdapter, RecordingProcessProbe
from tests.support.standalone import hosted_app
from tests.support.worker_http import bind_local_only, bind_transport
from winter_fleet.foundation.clock import ManualMonotonicClock, SystemClock, SystemMonotonicClock
from winter_fleet.foundation.usage_kind import UsageKind
from winter_fleet.runner.cli import runner as runner_group
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.harness.adapter import ResumeHandle, WorkerHandle, WorkerPreamble
from winter_fleet.runner.harness.claude_code.adapter import ClaudeCodeAdapter
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID, ClaudeCodeSection
from winter_fleet.runner.harness.internal.committed_corpus import CommittedCorpus
from winter_fleet.runner.harness.internal.process_launcher import ProcessLauncher
from winter_fleet.runner.harness.opencode.section import OPENCODE_HARNESS_ID, OpenCodeSection
from winter_fleet.runner.harness.overload import ProviderOverload
from winter_fleet.runner.harness.registry import HarnessBinding, HarnessRegistry, IHarnessRegistry
from winter_fleet.runner.harness.session_settings import SessionEnvironment, SessionSettings
from winter_fleet.runner.harness.transcript import IHarnessTranscriptSource, NullTranscriptSource
from winter_fleet.runner.harness.usage import UsageLimit, UsageSample
from winter_fleet.runner.harness.wiring import build_production_harnesses, first_bindings
from winter_fleet.runner.lifecycle.judgement.internal.elicitation_files import ElicitationFiles
from winter_fleet.runner.listeners import Listeners, Uds
from winter_fleet.runner.process.child_env import AllowlistedEnv
from winter_fleet.runner.process.internal.linux_process_probe import LinuxProcessProbe
from winter_fleet.runner.selftest.checks import SelfTest
from winter_fleet.runner.selftest.internal.subprocess_scratch_git import SubprocessScratchGit
from winter_fleet.runner.selftest.scratch_git import ScratchRepo
from winter_fleet.runner.selftest.service import SelfTestService

# A fake harness binary mimicking `mock-claude-code`'s CLI surface, extended to actually
# perform the trivial task: on a fresh spawn it edits and commits a file in its cwd.
_FAKE_HARNESS = """#!/usr/bin/env python3
import json
import subprocess
import sys

args = sys.argv[1:]
session = resume = prompt = None
i = 0
while i < len(args):
    a = args[i]
    if a == "--session-id": session = args[i + 1]; i += 2
    elif a == "--resume": resume = args[i + 1]; i += 2
    elif a == "--output-format": i += 2
    elif a == "--settings": i += 2
    elif a == "--permission-mode": i += 2
    elif a == "--model": i += 2
    elif a in ("-p", "--print"): i += 1
    else: prompt = a; i += 1
sid = resume or session or "auto"
if resume is None:
    with open("SELFTEST.txt", "w") as fh:
        fh.write("ok\\n")
    subprocess.run(["git", "add", "SELFTEST.txt"], check=True)
    subprocess.run(
        ["git", "-c", "user.email=worker@blizzard.local", "-c", "user.name=fake worker",
         "commit", "-q", "-m", "selftest: trivial edit"],
        check=True,
    )
    result = ""
else:
    result = "Assessed. <Choice>pass</Choice>"
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": result, "session_id": sid}))
"""

# A drifted harness binding: spawns and exits cleanly, but never performs the trivial
# edit+commit or emits a parseable `<Choice>` on resume — the shape a CLI update breaks.
_BROKEN_HARNESS = """#!/usr/bin/env python3
import json
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "", "session_id": "auto"}))
"""


def _fake_binary(tmp_path: Path, source: str = _FAKE_HARNESS) -> str:
    tmp_path.mkdir(parents=True, exist_ok=True)
    script = tmp_path / "fake-claude"
    script.write_text(source)
    script.chmod(script.stat().st_mode | stat.S_IEXEC | stat.S_IRUSR)
    return str(script)


# A fake OpenCode CLI: the same trivial edit+commit on a fresh run, a parseable verdict on a resumed one.
_FAKE_OPENCODE_HARNESS = """#!/usr/bin/env python3
import json
import subprocess
import sys

args = sys.argv[1:]
if args == ["--version"]:
    print("opencode 1.18.25")
    raise SystemExit(0)

session = args[args.index("--session") + 1] if "--session" in args else None
sid = session or "ses_selftest"

# Only a `run` performs the task. `export` carries no --session either, and is the one
# call the runner makes without a workdir — acting on it commits into the runner's cwd.
if session is None and args[:1] == ["run"]:
    with open("SELFTEST.txt", "w") as fh:
        fh.write("ok\\n")
    subprocess.run(["git", "add", "SELFTEST.txt"], check=True)
    subprocess.run(
        ["git", "-c", "user.email=worker@blizzard.local", "-c", "user.name=fake worker",
         "commit", "-q", "-m", "selftest: trivial edit"],
        check=True,
    )
    text = "Done."
else:
    text = "Assessed. <Choice>pass</Choice>"

events = [
    {"type": "step_start", "sessionID": sid,
     "part": {"id": "prt_start", "sessionID": sid, "messageID": "msg_1", "type": "step-start"}},
    {"type": "text", "sessionID": sid,
     "part": {"id": "prt_text", "sessionID": sid, "messageID": "msg_1", "type": "text", "text": text}},
    {"type": "step_finish", "sessionID": sid,
     "part": {"id": "prt_finish", "sessionID": sid, "messageID": "msg_1", "type": "step-finish",
              "reason": "stop", "cost": 0.0,
              "tokens": {"input": 1, "output": 1, "reasoning": 0, "cache": {"read": 0, "write": 0}}}},
]
for event in events:
    print(json.dumps(event), flush=True)
"""


def _fake_opencode_binary(tmp_path: Path) -> str:
    tmp_path.mkdir(parents=True, exist_ok=True)
    script = tmp_path / "fake-opencode"
    script.write_text(_FAKE_OPENCODE_HARNESS)
    script.chmod(script.stat().st_mode | stat.S_IEXEC | stat.S_IRUSR)
    return str(script)


# The job resource (component tier, TestClient)
# --------------------------------------------------------------------------- #


def _app_with_harness(spawn_executor: Executor, tmp_path: Path, binary: str) -> TestClient:
    config = RunnerConfig(root=tmp_path, db_url="sqlite://")
    probe = LinuxProcessProbe()
    adapter = ClaudeCodeAdapter(
        worker_env=AllowlistedEnv.of(()),
        binary=binary,
        process=probe,
        launcher=ProcessLauncher(probe, executor=spawn_executor, children=CHILDREN),
        versions=version_probe(),
    )
    harnesses = HarnessRegistry({CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=adapter)})
    return runner_client(create_runner_app(config, services={IHarnessRegistry: harnesses}))


def _poll_until_done(client: TestClient, selftest_id: str, timeout: float = 20.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        resp = client.get(f"/api/selftests/{selftest_id}")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        if body["settled"]:
            return body
        time.sleep(0.05)
    raise AssertionError(f"selftest {selftest_id} never finished within {timeout}s")


def test_selftest_runs_every_check_against_the_fake_harness_and_passes(
    tmp_path: Path, spawn_executor: Executor
) -> None:
    binary = _fake_binary(tmp_path / "bin")
    client = _app_with_harness(spawn_executor, tmp_path / "runner", binary)

    start = client.post("/api/selftests", json={"harness": "claude_code"})
    assert start.status_code == 201, start.text
    run = start.json()
    assert run["status"] == "running"
    assert run["settled"] is False
    assert run["harness"] == "claude_code"

    run = _poll_until_done(client, run["id"])

    assert run["status"] == "passed", run
    assert run["settled"] is True
    names = [c["name"] for c in run["checks"]]
    assert names == [
        "spawn_session_id",
        "end_to_end_edit_commit",
        "verdict_elicitation",
        "automated_resume",
        "resume_command",
        "usage_parsing",
        "transcript_readability",
    ]
    assert all(c["passed"] for c in run["checks"]), run["checks"]


def test_selftest_reports_the_failing_checks_on_a_drifted_harness(tmp_path: Path, spawn_executor: Executor) -> None:
    binary = _fake_binary(tmp_path / "bin", source=_BROKEN_HARNESS)
    client = _app_with_harness(spawn_executor, tmp_path / "runner", binary)

    start = client.post("/api/selftests", json={"harness": "claude_code"})
    run = _poll_until_done(client, start.json()["id"])

    assert run["status"] == "failed"
    assert run["settled"] is True
    by_name = {c["name"]: c for c in run["checks"]}
    # Process mechanics still work — spawn, resume, and resume_command exercise only
    # what ClaudeCodeAdapter itself controls.
    assert by_name["spawn_session_id"]["passed"] is True
    assert by_name["automated_resume"]["passed"] is True
    assert by_name["resume_command"]["passed"] is True
    # The harness itself drifted: no edit landed, and the resume yields no verdict.
    assert by_name["end_to_end_edit_commit"]["passed"] is False
    assert by_name["verdict_elicitation"]["passed"] is False


def test_selftest_skips_downstream_checks_when_the_binary_cannot_spawn(
    tmp_path: Path, spawn_executor: Executor
) -> None:
    # A missing binary (an uninstalled/renamed harness — the sharpest drift case)
    # fails the checks runner before a single subprocess starts.
    missing_binary = str(tmp_path / "no-such-harness")
    client = _app_with_harness(spawn_executor, tmp_path / "runner", missing_binary)

    start = client.post("/api/selftests", json={"harness": "claude_code"})
    run = _poll_until_done(client, start.json()["id"])

    assert run["status"] == "failed"
    assert run["settled"] is True
    by_name = {c["name"]: c for c in run["checks"]}
    assert by_name["spawn_session_id"]["passed"] is False
    assert "spawn raised" in by_name["spawn_session_id"]["detail"]
    for name in ("end_to_end_edit_commit", "verdict_elicitation", "automated_resume", "resume_command"):
        assert by_name[name]["passed"] is False
        assert "skipped" in by_name[name]["detail"]


def test_unknown_harness_is_rejected_naming_the_configured_ones(tmp_path: Path, spawn_executor: Executor) -> None:
    binary = _fake_binary(tmp_path / "bin")
    client = _app_with_harness(spawn_executor, tmp_path / "runner", binary)

    resp = client.post("/api/selftests", json={"harness": "codex"})

    assert resp.status_code == 422, resp.text
    assert "codex" in resp.json()["detail"]
    assert "claude_code" in resp.json()["detail"]


def test_unknown_harness_on_the_host_free_app_names_no_configured_harnesses(tmp_path: Path) -> None:
    # No `harness` bound at all (the host-free app shape) — the registry is empty,
    # so even the one real name is unknown, and the message says so honestly.
    client = runner_client(create_runner_app(RunnerConfig(root=tmp_path, db_url="sqlite://")))

    resp = client.post("/api/selftests", json={"harness": "claude_code"})

    assert resp.status_code == 422, resp.text
    assert "none configured" in resp.json()["detail"]


def test_get_unknown_selftest_id_is_404(tmp_path: Path, spawn_executor: Executor) -> None:
    client = _app_with_harness(spawn_executor, tmp_path / "runner", _fake_binary(tmp_path / "bin"))

    resp = client.get("/api/selftests/self_does_not_exist")

    assert resp.status_code == 404


# The canary must not itself hang or leak (findings folded into a7c082f)
# --------------------------------------------------------------------------- #


class _StubScratchGit:
    """Yields a pre-made scratch dir instantly — these tests are about the adapter
    and process seams, not git."""

    def __init__(self, workdir: Path) -> None:
        self._workdir = workdir

    @contextmanager
    def new_scratch_repo(self) -> Generator[ScratchRepo]:
        yield ScratchRepo(workdir=str(self._workdir))

    def commit_count(self, workdir: str) -> int:
        return 1


class _NeverAliveProcessProbe:
    """A process probe reporting every pid already exited — the poll loops it backs
    (exit-is-done, the resume reap) resolve on their first check."""

    def is_alive(self, pid: int, process_start_time: str) -> bool:
        return False

    def start_time(self, pid: int) -> str | None:
        return None

    def group_alive(self, pgid: int) -> bool:
        return False

    def kill(self, pid: int) -> None:
        return None

    def kill_group(self, pgid: int) -> None:
        return None

    def interrupt_group(self, pgid: int) -> None:
        return None


class _HangingAdapter:
    """A fake coding-harness adapter whose ``spawn`` never returns — the wedged-harness
    shape a real drifted/hung CLI can produce, and the run-budget timeout exists to
    catch."""

    def launch_settings(
        self,
        model: str | None = None,
        effort: str | None = None,
        compaction_window: str | None = None,
        *,
        prompt_prefix: str = "",
    ) -> SessionSettings:
        return SessionSettings(
            model,
            effort,
            compaction_window,
            environment=SessionEnvironment((), "/bin/bash"),
            prompt_prefix=prompt_prefix,
        )

    def observe_version(self) -> str | None:
        return "test"

    def spawn(
        self,
        envelope: object,
        preamble: object,
        session_hint: str | None,
        resume_from: str | None = None,
        *,
        model: str | None = None,
        effort: str | None = None,
        compaction_window: str | None = None,
        session_settings: SessionSettings | None = None,
    ) -> WorkerHandle:
        threading.Event().wait()  # blocks forever
        raise AssertionError("unreachable")

    def honors_session_hint(self) -> bool:
        return True

    def resume_with_message(
        self,
        session_cwd: str,
        session_id: str,
        message: str,
        stdout_path: str = "",
        *,
        preamble: WorkerPreamble | None = None,
        chunk_id: str = "",
        model: str | None = None,
        effort: str | None = None,
        compaction_window: str | None = None,
        session_settings: SessionSettings | None = None,
    ) -> ResumeHandle:
        raise AssertionError("unreachable — spawn never returns")

    def resume_command(
        self,
        session_cwd: str,
        session_id: str,
        *,
        model: str | None = None,
        effort: str | None = None,
        attended: bool = False,
    ) -> str:
        raise AssertionError("unreachable — spawn never returns")

    def identity_env(self, preamble: WorkerPreamble, chunk_id: str, session_id: str) -> dict[str, str]:
        raise AssertionError("unreachable — spawn never returns")

    def orphan(self, session_id: str) -> None:
        raise AssertionError("unreachable — spawn never returns")

    def reconcile(self, session_ids: Sequence[str]) -> int:
        raise AssertionError("unreachable — spawn never returns")

    def judge(
        self,
        session_cwd: str,
        session_id: str,
        judgement_prompt: str,
        output_path: str,
        *,
        preamble: WorkerPreamble | None = None,
        chunk_id: str = "",
        effort: str | None = None,
        model: str | None = None,
        compaction_window: str | None = None,
        session_settings: SessionSettings | None = None,
    ) -> WorkerHandle:
        raise AssertionError("unreachable — spawn never returns")

    def parse_verdict(self, output: str) -> str | None:
        raise AssertionError("unreachable — spawn never returns")

    def parse_assessment(self, output: str) -> str:
        raise AssertionError("unreachable — spawn never returns")

    def has_usable_output(self, output: str) -> bool:
        raise AssertionError("unreachable — spawn never returns")

    def resolve_model(self, preferences: Sequence[str]) -> str:
        return "fake-model"

    def resolve_model_strict(self, preferences: Sequence[str]) -> str | None:
        return "fake-model" if preferences else None

    def resolve_effort(self, value: str | None) -> str | None:
        return value

    def resolve_compaction_window(self, value: str | None) -> str | None:
        return value

    def resolvable_tier_ids(self) -> tuple[str, ...]:
        return ()

    def supported_models(self) -> tuple[str, ...]:
        return ()

    def needs_usage_transcript(self, output: str, *, model: str | None = None) -> bool:
        return False

    def parse_usage(
        self,
        output: str,
        kind: UsageKind,
        *,
        model: str | None = None,
        transcript_lines: Sequence[str] = (),
        invocation_start: datetime | None = None,
        invocation_end: datetime | None = None,
    ) -> UsageSample | None:
        raise AssertionError("unreachable — spawn never returns")

    def sum_transcript_usage(
        self,
        lines: Sequence[str],
        kind: UsageKind,
        *,
        model: str | None = None,
        observed: str | None = None,
        invocation_start: datetime | None = None,
        invocation_end: datetime | None = None,
    ) -> UsageSample:
        raise AssertionError("unreachable — spawn never returns")

    def observed_model(self, lines: Sequence[str]) -> str | None:
        raise AssertionError("unreachable — spawn never returns")

    def launched_effort(self, model: str | None, effort: str | None) -> str | None:
        raise AssertionError("unreachable — spawn never returns")

    def classify_usage_limit(self, output: str, lines: Sequence[str], now: datetime) -> UsageLimit | None:
        raise AssertionError("unreachable — spawn never returns")

    def classify_provider_overload(self, output: str, lines: Sequence[str]) -> ProviderOverload | None:
        raise AssertionError("unreachable — spawn never returns")

    def transcript_source(self) -> IHarnessTranscriptSource:
        return NullTranscriptSource()


def test_selftest_run_that_exceeds_its_budget_fails_loudly_instead_of_hanging(tmp_path: Path) -> None:
    # The wedged check (`spawn` blocks forever) never returns on its own — the fix
    # under test is the service's own wall-clock budget resolving the run anyway.
    service = SelfTestService(
        scratch_git=_StubScratchGit(tmp_path / "scratch"),
        process=_NeverAliveProcessProbe(),
        monotonic_clock=SystemMonotonicClock(),
        elicitation_replies=ElicitationFiles(root=""),
        clock=SystemClock(),
        run_budget_seconds=0.2,
    )
    registry = HarnessRegistry({"claude_code": HarnessBinding(adapter=_HangingAdapter())})
    client = runner_client(
        create_runner_app(
            RunnerConfig(root=tmp_path / "runner", db_url="sqlite://"),
            services={IHarnessRegistry: registry, SelfTestService: service},
        )
    )

    start = client.post("/api/selftests", json={"harness": "claude_code"})
    assert start.status_code == 201, start.text

    run = _poll_until_done(client, start.json()["id"], timeout=5.0)

    assert run["status"] == "failed", run
    assert run["checks"] == []
    assert run["error"] is not None and "budget" in run["error"]


def test_unavailable_harness_adapter_is_rejected_as_service_unavailable(tmp_path: Path) -> None:
    # `claude_code` is registered but its binding carries no adapter (known-but-adapterless)
    # — a recorded owner this runner cannot currently serve, never a default substitute.
    registry = HarnessRegistry({"claude_code": HarnessBinding(adapter=None)})
    service = SelfTestService(
        scratch_git=_StubScratchGit(tmp_path / "scratch"),
        process=_NeverAliveProcessProbe(),
        monotonic_clock=SystemMonotonicClock(),
        elicitation_replies=ElicitationFiles(root=""),
        clock=SystemClock(),
    )
    client = runner_client(
        create_runner_app(
            RunnerConfig(root=tmp_path / "runner", db_url="sqlite://"),
            services={IHarnessRegistry: registry, SelfTestService: service},
        )
    )

    resp = client.post("/api/selftests", json={"harness": "claude_code"})

    assert resp.status_code == 503, resp.text
    assert "claude_code" in resp.json()["detail"]


def test_resume_check_reaps_the_resumed_pid_before_the_scratch_repo_is_torn_down(tmp_path: Path) -> None:
    probe = RecordingProcessProbe()
    adapter = FixedPidAdapter(spawn_pid=111, resume_pid=222)

    checks = SelfTest(
        adapter,
        SubprocessScratchGit(children=CHILDREN, env=tool_env()),
        probe,
        SystemMonotonicClock(),
        ElicitationFiles(root=""),
    ).run()

    by_name = {c.name: c for c in checks}
    # `_FixedPidAdapter` never actually edits/commits, so `end_to_end_edit_commit`
    # legitimately fails — irrelevant to what this test is proving.
    assert by_name["automated_resume"].passed is True, checks
    # The resumed pid `resume_with_message` handed back must be killed before
    # `SelfTest.run` returns and the scratch repo is torn down.
    assert probe.killed == [222]


# The CLI verb, against a real daemon over its socket
# --------------------------------------------------------------------------- #


def _init_runner_with_binary(tmp_path: Path, binary: str) -> Path:
    root = tmp_path / "runner"
    result = init_runner().invoke(runner_group, ["init", str(root)], env={"BZ_HARNESS_BINARY": binary})
    assert result.exit_code == 0, result.output
    return root


@contextmanager
def _serve_local_api(root: Path) -> Generator[Path]:
    """A live runner daemon's local API on its real unix socket.

    The CLI verb is a pure client of this API, driven against a real server over a
    real socket rather than a stubbed transport. The runner is bound to the id its host file configures."""
    config = load_runner_config(root, port=0)
    app = hosted_app(config).app
    sockets = Listeners.of(config).bound()
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    thread = threading.Thread(target=lambda: server.run(sockets=sockets), daemon=True)
    thread.start()
    try:
        _await_socket(config.socket_path)
        yield config.socket_path
    finally:
        server.should_exit = True
        thread.join(timeout=10.0)
        Uds(config.socket_path).unlink()


def _await_socket(path: Path, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    transport = httpx2.HTTPTransport(uds=str(path))
    with httpx2.Client(transport=transport, base_url="http://runner") as client:
        while time.monotonic() < deadline:
            try:
                if client.get("/api/health").status_code == 200:
                    return
            except httpx2.HTTPError:
                pass
            time.sleep(0.05)
    raise AssertionError(f"runner local API never came up on {path}")


@pytest.mark.usefixtures("short_host_sockets")
def test_cli_selftest_prints_every_check_and_exits_zero_on_success(tmp_path: Path) -> None:
    root = _init_runner_with_binary(tmp_path, _fake_binary(tmp_path / "bin"))
    with _serve_local_api(root):
        result = bind_local_only().runner.invoke(runner_group, ["selftest", "claude_code", "--dir", str(root)])

    assert result.exit_code == 0, result.output
    assert "[PASS] spawn_session_id" in result.output
    assert "[PASS] end_to_end_edit_commit" in result.output
    assert "[PASS] verdict_elicitation" in result.output
    assert "[PASS] automated_resume" in result.output
    assert "[PASS] resume_command" in result.output
    assert "[PASS] usage_parsing" in result.output
    assert "[PASS] transcript_readability" in result.output
    assert "passed for claude_code" in result.output


@pytest.mark.usefixtures("short_host_sockets")
def test_cli_selftest_exits_non_zero_and_prints_the_failure_on_a_drifted_harness(tmp_path: Path) -> None:
    root = _init_runner_with_binary(tmp_path, _fake_binary(tmp_path / "bin", source=_BROKEN_HARNESS))
    with _serve_local_api(root):
        result = bind_local_only().runner.invoke(runner_group, ["selftest", "claude_code", "--dir", str(root)])

    assert result.exit_code != 0
    assert "[FAIL] end_to_end_edit_commit" in result.output
    assert "[FAIL] verdict_elicitation" in result.output
    assert "FAILED for claude_code" in result.output


@pytest.mark.usefixtures("short_host_sockets")
def test_cli_selftest_rejects_an_unknown_harness(tmp_path: Path) -> None:
    root = _init_runner_with_binary(tmp_path, _fake_binary(tmp_path / "bin"))
    with _serve_local_api(root):
        result = bind_local_only().runner.invoke(runner_group, ["selftest", "codex", "--dir", str(root)])

    assert result.exit_code != 0
    assert "codex" in result.output
    assert "claude_code" in result.output


def test_both_production_bindings_pass_every_selftest_check(tmp_path: Path, spawn_executor: Executor) -> None:
    """Proven against the REAL, production-composed two-harness registry, never
    hand-written fakes: both `claude_code` and `opencode` must pass every check, including
    OpenCode's own stdout-injection requirement on spawn and resume."""
    config = RunnerConfig(
        root=tmp_path / "runner",
        db_url="sqlite://",
        harness_sections=sections(
            ClaudeCodeSection(binary=_fake_binary(tmp_path / "claude-bin")),
            OpenCodeSection(binary=_fake_opencode_binary(tmp_path / "opencode-bin")),
        ),
    )
    harnesses, _ = build_production_harnesses(
        config.harness_settings(NO_TRACING),
        selection=first_bindings(),
        process=LinuxProcessProbe(),
        executor=spawn_executor,
        children=CHILDREN,
        clock=SystemClock(),
        monotonic_clock=SystemMonotonicClock(),
        spawn_roots=(),
        corpus=CommittedCorpus(),
        versions=version_probe(),
    )
    client = runner_client(create_runner_app(config, services={IHarnessRegistry: harnesses}))

    for harness_id in (CLAUDE_CODE_HARNESS_ID, OPENCODE_HARNESS_ID):
        start = client.post("/api/selftests", json={"harness": harness_id})
        assert start.status_code == 201, start.text

        run = _poll_until_done(client, start.json()["id"])

        assert run["status"] == "passed", (harness_id, run)
        assert all(c["passed"] for c in run["checks"]), (harness_id, run["checks"])


def test_cli_selftest_refuses_a_daemon_that_never_finishes_once_the_poll_deadline_passes_in_virtual_time(
    tmp_path: Path,
) -> None:
    def answers_running_forever(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/api/host/runners":
            return httpx2.Response(
                200, json={"items": [{"name": "r1", "runner_id": "rn_1", "state": "serving", "served": True}]}
            )
        return httpx2.Response(
            200, json={"id": "st_1", "harness": "claude_code", "status": "running", "settled": False, "checks": []}
        )

    bound = bind_transport(answers_running_forever)
    monotonic = ManualMonotonicClock()
    carrier = replace(bound.collaborators, monotonic_clock=monotonic)

    result = CliRunner().invoke(
        runner_group, ["selftest", "claude_code", "--runner-url", "http://runner.test"], obj=carrier
    )

    assert result.exit_code != 0
    assert "selftest st_1 did not finish within 600s" in result.output
    assert monotonic.reading > 600.0
