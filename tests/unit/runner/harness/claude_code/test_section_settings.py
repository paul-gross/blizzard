"""The `[claude_code]` default model and transcript limits reach the launch and the transcript source they bound."""

from __future__ import annotations

import shutil
import subprocess
from concurrent.futures import Executor
from dataclasses import replace
from pathlib import Path

import pytest

from tests.support import transcript_fixtures as fx
from tests.support.child_launch import CHILDREN, version_probe
from tests.support.config_inputs import init_host
from tests.support.harness_sections import claude_code
from tests.support.runner_fakes import NO_TRACING, FakeProbe, make_envelope
from winter_fleet.foundation.clock import SystemClock, SystemMonotonicClock
from winter_fleet.runner.environments.provider import AcquiredEnvironment
from winter_fleet.runner.harness.adapter import WorkerPreamble
from winter_fleet.runner.harness.claude_code.declaration import CLAUDE_CODE_DECLARATION
from winter_fleet.runner.harness.claude_code.section import ClaudeCodeSection
from winter_fleet.runner.harness.claude_code.transcript import ClaudeCodeTranscriptSource
from winter_fleet.runner.harness.claude_code.transcript_limits import TranscriptLimits
from winter_fleet.runner.harness.internal.committed_corpus import CommittedCorpus
from winter_fleet.runner.harness.internal.process_launcher import ProcessLauncher
from winter_fleet.runner.harness.registry import HarnessBinding
from winter_fleet.runner.harness.wiring import shared_inputs


class _Spawned:
    pid = 9_999_999


def _binding(tmp_path: Path, spawn_executor: Executor, section: ClaudeCodeSection) -> HarnessBinding:
    config = init_host(tmp_path / "runtime").runner_config()
    shared = replace(shared_inputs(config.harness_settings(NO_TRACING)), transcripts_root=str(tmp_path / "projects"))
    probe = FakeProbe()
    return CLAUDE_CODE_DECLARATION.assemble(
        section,
        shared,
        process=probe,
        launcher=ProcessLauncher(probe, executor=spawn_executor, children=CHILDREN),
        children=CHILDREN,
        clock=SystemClock(),
        monotonic_clock=SystemMonotonicClock(),
        health_roots=("",),
        corpus=CommittedCorpus(),
        versions=version_probe(),
    ).binding


def test_a_launch_naming_no_model_passes_the_configured_default(
    tmp_path: Path, spawn_executor: Executor, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: list[list[str]] = []

    def _popen(cmd: list[str], **kwargs: object) -> _Spawned:
        captured.append(cmd)
        return _Spawned()

    monkeypatch.setattr(subprocess, "Popen", _popen)

    def _which(binary: str, path: object = None) -> str:
        return f"/usr/bin/{binary}"

    monkeypatch.setattr(shutil, "which", _which)
    config = init_host(tmp_path / "runtime").runner_config()
    adapter = _binding(
        tmp_path, spawn_executor, replace(claude_code(config), binary="claude", default_model="claude-configured-1")
    ).adapter
    assert adapter is not None
    preamble = WorkerPreamble(
        environments=[AcquiredEnvironment(environment_id="e1", workdir="/ws/e1")],
        lease_id="lease_1",
        local_api_url="http://127.0.0.1:8431",
    )

    adapter.spawn(
        make_envelope("ch_1", "build", node_id="nd_build", choices=[("pass", "ok")]),
        preamble,
        session_hint="sid",
        session_settings=adapter.launch_settings(),
    )

    (cmd,) = captured
    assert cmd[cmd.index("--model") + 1] == "claude-configured-1"


def test_the_transcript_source_reads_within_the_configured_limits(tmp_path: Path, spawn_executor: Executor) -> None:
    lines = [fx.user_env(f"msg-{i}", uuid=f"u{i}") for i in range(200)]
    cap = max(len(line.encode("utf-8")) for line in lines) * 3
    project = tmp_path / "projects" / "-ws-e1"
    project.mkdir(parents=True)
    (project / "sess-1.jsonl").write_text("\n".join(lines) + "\n")
    config = init_host(tmp_path / "runtime").runner_config()
    section = replace(claude_code(config), transcript_limits=TranscriptLimits(max_file_bytes=cap))

    source = _binding(tmp_path, spawn_executor, section).transcript_source
    assert isinstance(source, ClaudeCodeTranscriptSource)
    batch = source.turns_since("sess-1", spawn_cwd="/ws/e1", since=None)
    reconstituted = source.at_root(str(tmp_path / "projects")).turns_since("sess-1", spawn_cwd="/ws/e1", since=None)

    assert batch.truncated is True and len(batch.turns) < 4
    assert batch.turns[-1].text == "msg-199"
    assert reconstituted.truncated is True and len(reconstituted.turns) == len(batch.turns)
