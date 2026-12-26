"""Sentinel working directory and prompt delivery through the runner launch seam."""

from __future__ import annotations

import os
import stat
from concurrent.futures import Executor
from pathlib import Path

import pytest

from tests.support.child_launch import CHILDREN
from winter_fleet.runner.harness.internal.process_launcher import ProcessLauncher
from winter_fleet.runner.process.child_env import AllowlistedEnv
from winter_fleet.runner.process.child_processes import Stream
from winter_fleet.runner.process.internal.linux_process_probe import LinuxProcessProbe
from winter_fleet.runner.sentinels.internal.conversation_directory import conversation_directory


@pytest.mark.parametrize("deferred", [False, True])
@pytest.mark.parametrize("prompt", [None, "notes λ\n" * 32768 + "end"], ids=["worker", "large-prompt"])
def test_child_reads_whole_input_then_eof(
    tmp_path: Path, spawn_executor: Executor, deferred: bool, prompt: str | None
) -> None:
    launcher = ProcessLauncher(LinuxProcessProbe(), executor=spawn_executor, children=CHILDREN)
    with conversation_directory(tmp_path, "conversation") as directory:
        assert directory == tmp_path / "sentinels" / "conversation"
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700
        assert not list(directory.iterdir())
        with (directory / "received").open("wb") as output:
            child = launcher.launch(
                ["/bin/cat"],
                cwd=str(directory),
                env=AllowlistedEnv.of(()).tool(),
                stdin=prompt,
                stdout=output,
                stderr=Stream.INHERIT,
                defer_disarm=deferred,
            )
            child.confirm_durable()
            assert os.waitpid(child.pid, 0)[1] == 0
        assert (directory / "received").read_bytes() == (prompt or "").encode()
    assert not directory.exists()


def test_failed_session_cleans_up_only_its_own_directory(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="failed"), conversation_directory(tmp_path, "active") as directory:
        with pytest.raises(FileExistsError), conversation_directory(tmp_path, "active"):
            pytest.fail("adopted active directory")
        assert directory.exists()
        raise RuntimeError("failed")
    assert not (tmp_path / "sentinels" / "active").exists()
