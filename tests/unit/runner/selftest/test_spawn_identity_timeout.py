"""The selftest's spawn check, which reads no runner settings, waits the identity timeout its key declares."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from tests.support.runner_fakes import FakeHarness, FakeProbe
from winter_fleet.foundation.clock import ManualMonotonicClock
from winter_fleet.runner.config_keys import HOST_REGISTRY
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.lifecycle.judgement.internal.elicitation_files import ElicitationFiles
from winter_fleet.runner.selftest.checks import Scratch, Spawn
from winter_fleet.runner.selftest.scratch_git import ScratchRepo


class _UnusedScratchGit:
    """The spawn check never reaches the scratch repo's git."""

    @contextmanager
    def new_scratch_repo(self) -> Generator[ScratchRepo]:
        raise AssertionError("unreachable — the spawn check mints no repo")
        yield  # pragma: no cover

    def commit_count(self, workdir: str) -> int:
        raise AssertionError("unreachable — the spawn check counts no commits")


def test_the_selftest_spawn_waits_the_declared_identity_timeout(tmp_path: Path) -> None:
    harness = FakeHarness(
        handle=WorkerHandle(session_id="s", pid=1, process_start_time="0", pgid=1), verdict=None, identity_failures=1
    )
    scratch = Scratch(
        adapter=harness,
        scratch_git=_UnusedScratchGit(),
        process=FakeProbe(),
        monotonic_clock=ManualMonotonicClock(),
        elicitation_replies=ElicitationFiles(root=""),
        workdir=str(tmp_path),
        session_id="selftest-s",
    )

    spawn = Spawn.of(scratch)

    declared = HOST_REGISTRY.key("runner[].harness.identity_timeout_seconds")
    assert declared is not None and declared.default == 60.0
    assert spawn.handle is None and spawn.result.passed is False
    assert harness.failing_identity_handles[0].awaited_timeouts == [declared.default]
