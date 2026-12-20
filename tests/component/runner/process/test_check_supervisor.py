"""Real shell processes; detached descendants are outside the shell's process group."""

import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from tests.support.child_launch import CHECKS, supervisor_for
from winter_fleet.runner.process.check_supervisor import CleanupUnproven
from winter_fleet.runner.process.check_tail import CapturedStream


def test_barrier_then_independent_groups_and_receipt(tmp_path: Path) -> None:
    assert CHECKS.supported()
    receipt = tmp_path / "receipt"
    cancel = threading.Event()
    with supervisor_for(receipt) as supervisor:
        with pytest.raises(RuntimeError, match="authorized"):
            supervisor.run(tmp_path, "touch bad", 1, cancel)
        assert not (tmp_path / "bad").exists()
        supervisor.start()
        assert supervisor.run(tmp_path, "kill -TERM $$", 2, cancel).exit_code == -signal.SIGTERM
        assert supervisor.run(tmp_path, "exit 127", 2, cancel).exit_code == 127
        assert not receipt.exists()
        supervisor.finish()
        assert receipt.read_bytes() == b"clean\n"
        assert Path(f"/proc/{supervisor.pid}").exists()
    assert not Path(f"/proc/{supervisor.pid}").exists()


def test_failed_exec_is_not_an_exit(tmp_path: Path) -> None:
    with supervisor_for(tmp_path / "receipt") as supervisor:
        supervisor.start()
        with pytest.raises(RuntimeError, match="spawn"):
            supervisor.run(tmp_path, "bad\0command", 1, threading.Event())


@pytest.mark.parametrize("size", [2**20, 2**30])
def test_parallel_streams_without_newlines(tmp_path: Path, size: int, capfd: pytest.CaptureFixture[str]) -> None:
    with supervisor_for(tmp_path / "receipt") as supervisor:
        supervisor.start()
        result = supervisor.run(
            tmp_path,
            f"head -c {size} /dev/zero & head -c {size} /dev/zero >&2; wait; printf out; printf err >&2",
            90,
            threading.Event(),
        )
        assert result.exit_code == 0
        assert result.stdout == CapturedStream("\0" * 8189 + "out", True)
        assert result.stderr == CapturedStream("\0" * 8189 + "err", True)
        assert not list(tmp_path.iterdir())
        assert capfd.readouterr() == ("", "")


@pytest.mark.parametrize("stop", ["timeout", "cancel", "eof"])
def test_detached_pipe_holder_is_reaped(tmp_path: Path, stop: str) -> None:
    receipt = tmp_path / "receipt"
    pidfile = tmp_path / "child"
    cancel = threading.Event()
    command = """setsid sh -c 'echo $$ >child; exec sleep 60' & exit 0"""
    with supervisor_for(receipt) as supervisor:
        supervisor.start()
        if stop == "timeout":
            result = supervisor.run(tmp_path, command, 0.5, cancel)
            assert result.timed_out and result.exit_code is None
        else:
            timer = threading.Timer(0.5, cancel.set if stop == "cancel" else supervisor.cancel)
            timer.start()
            with pytest.raises(RuntimeError):
                supervisor.run(tmp_path, command, 10, cancel)
            timer.join()
    assert receipt.exists()
    assert not Path(f"/proc/{int(pidfile.read_text())}").exists()


def test_normal_exit_reaps_detached_background_process_without_pipes(tmp_path: Path) -> None:
    with supervisor_for(tmp_path / "receipt") as supervisor:
        supervisor.start()
        result = supervisor.run(
            tmp_path,
            """setsid sh -c 'echo $$ >child; exec sleep 60' >/dev/null 2>&1 & while ! test -s child; do :; done""",
            3,
            threading.Event(),
        )
        assert result.exit_code == 0
        assert not Path(f"/proc/{int((tmp_path / 'child').read_text())}").exists()


def test_dead_supervisor_cannot_authorize_reuse(tmp_path: Path) -> None:
    with pytest.raises(CleanupUnproven), supervisor_for(tmp_path / "receipt") as supervisor:
        supervisor.start()
        os.kill(supervisor.pid, signal.SIGKILL)
        time.sleep(0.05)
        with pytest.raises((RuntimeError, BrokenPipeError)):
            supervisor.run(tmp_path, "touch bad", 1, threading.Event())
    assert not list(tmp_path.iterdir())


def test_runner_crash_while_detached_child_holds_pipes(tmp_path: Path) -> None:
    runner = """
import os, threading, time
from pathlib import Path
from winter_fleet.runner.process.check_supervisor import CheckSupervisor
from winter_fleet.runner.process.internal.linux_check_channel import LinuxCheckSupervision
from winter_fleet.runner.process.child_env import AllowlistedEnv
from winter_fleet.runner.process.wiring import child_processes
from winter_fleet.foundation.clock import SystemMonotonicClock
clock = SystemMonotonicClock()
checks = LinuxCheckSupervision(child_processes(clock), clock)

def crash():
    while not Path("child").is_file():
        time.sleep(0.01)
    os._exit(42)

with CheckSupervisor(checks.channel(Path("receipt"), AllowlistedEnv.of(()).tool())) as supervisor:
    supervisor.start()
    threading.Thread(target=crash, daemon=True).start()
    supervisor.run(Path.cwd(), "setsid sh -c 'echo $$ >child; exec sleep 15' & wait", 20, threading.Event())
"""
    process = subprocess.run([sys.executable, "-I", "-c", runner], cwd=tmp_path, timeout=5)
    assert process.returncode == 42
    deadline = time.monotonic() + 9
    while not (tmp_path / "receipt").exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert (tmp_path / "receipt").read_bytes() == b"clean\n"
    assert not Path(f"/proc/{int((tmp_path / 'child').read_text())}").exists()
