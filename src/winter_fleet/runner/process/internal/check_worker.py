"""Single-threaded Linux subreaper. Only this process owns (and reaps) check children."""

from __future__ import annotations

import ctypes
import json
import os
import select
import signal
import sys
from contextlib import suppress
from dataclasses import asdict
from pathlib import Path

from winter_fleet.foundation.clock import IMonotonicClock, SystemMonotonicClock
from winter_fleet.runner.process.check_tail import CapturedExit, CheckTail
from winter_fleet.runner.process.child_env import AllowlistedEnv, ChildEnv
from winter_fleet.runner.process.child_processes import IChildProcesses, ISpawnedChild, Stream
from winter_fleet.runner.process.internal.subprocess_child_processes import SubprocessChildProcesses

_CHILDREN = Path(f"/proc/self/task/{os.getpid()}/children")
_SET_CHILD_SUBREAPER = 36


def _enable() -> None:
    if ctypes.CDLL(None).prctl(_SET_CHILD_SUBREAPER, 1, 0, 0, 0):
        raise OSError("subreaper unavailable")
    _CHILDREN.read_bytes()
    fd = os.pidfd_open(os.getpid())
    try:
        signal.pidfd_send_signal(fd, 0)
    finally:
        os.close(fd)


def _kill_children() -> None:
    # No other thread reaps. Even an exiting child's PID cannot be reused
    # between reading this list and opening its pidfd.
    for pid in _CHILDREN.read_bytes().split():
        with suppress(ProcessLookupError):
            fd = os.pidfd_open(int(pid))
            try:
                signal.pidfd_send_signal(fd, signal.SIGKILL)
            finally:
                os.close(fd)


def _reap(shell: ISpawnedChild | None = None) -> bool:
    # The handle owns the shell status. Only reap adopted children after it has collected that status.
    if shell is not None and shell.poll() is None:
        return False
    while True:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return True
        if not pid:
            return False


class _Capture:
    def __init__(self, child: ISpawnedChild, clock: IMonotonicClock) -> None:
        assert child.stdout and child.stderr
        self.child = child
        self._clock = clock
        self.out = CheckTail()
        self.err = CheckTail()
        self.streams = {child.stdout.fileno(): self.out, child.stderr.fileno(): self.err}
        self.failed = False

    def _drain(self, ready: list[int]) -> None:
        for fd in ready:
            if fd not in self.streams:
                continue
            try:
                data = os.read(fd, 65536)
            except OSError:
                self.failed = True
                data = b""
            if data:
                self.streams[fd].append(data)
            else:
                del self.streams[fd]

    def wait(self, owner: int, deadline: float) -> CapturedExit:
        pidfd = None
        timed_out = False
        cancelled = False
        done = False
        try:
            pidfd = os.pidfd_open(self.child.pid)
            while not done or self.streams:
                remaining = deadline - self._clock.monotonic()
                if remaining <= 0:
                    timed_out = True
                    break
                watch = [owner, *self.streams]
                if not done:
                    watch.append(pidfd)
                ready = select.select(watch, [], [], remaining)[0]
                if owner in ready:
                    cancelled = True
                    break
                done |= pidfd in ready
                self._drain(ready)
                if self.failed:
                    break
        finally:
            if pidfd is not None:
                os.close(pidfd)
            self._cleanup(timed_out or cancelled or self.failed or not done)
        if self.failed or cancelled:
            raise OSError("check interrupted")
        return CapturedExit(None if timed_out else self.child.poll(), timed_out, self.out.capture(), self.err.capture())

    def _cleanup(self, terminate: bool) -> None:
        # The shell is still unreaped here. Never target its numeric group after reaping.
        if terminate:
            with suppress(ProcessLookupError):
                os.killpg(self.child.pid, signal.SIGTERM)
        grace = self._clock.monotonic() + (2 if terminate else 0)
        deadline = grace + 5
        while True:
            empty = _reap(self.child)
            if empty and not self.streams:
                return
            now = self._clock.monotonic()
            if now >= deadline:
                if empty:
                    self.failed = True
                    return
                # No receipt: the owner must quarantine this environment.
                os._exit(2)
            if not empty and now >= grace:
                _kill_children()
            self._drain(select.select(list(self.streams), [], [], 0.01)[0])


def _run(
    owner: int,
    clock: IMonotonicClock,
    children: IChildProcesses,
    env: ChildEnv,
    cwd: str,
    device: int,
    inode: int,
    command: str,
    timeout: float,
) -> CapturedExit:
    directory = os.open(cwd, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory)
        if (info.st_dev, info.st_ino) != (device, inode):
            raise OSError("check directory replaced")
        if select.select([owner], [], [], 0)[0]:
            raise OSError("ownership lost")
        child = children.spawn(
            ["/bin/sh", "-c", command],
            cwd=f"/proc/self/fd/{directory}",
            env=env,
            stdout=Stream.PIPE,
            stderr=Stream.PIPE,
        )
    finally:
        os.close(directory)
    assert child.stdout and child.stderr
    with child.stdout, child.stderr:
        return _Capture(child, clock).wait(owner, clock.monotonic() + timeout)


def _receipt(path: Path) -> None:
    if not _reap():
        os._exit(2)
    with path.with_suffix(path.suffix + ".tmp").open("xb") as output:
        output.write(b"clean\n")
        output.flush()
        os.fsync(output.fileno())
        os.replace(output.name, path)
    directory = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _serve(owner: int, receipt: Path, clock: IMonotonicClock, children: IChildProcesses, env: ChildEnv) -> None:
    _enable()
    # The runner may go away in any phase, including while we're sending
    # an acknowledgement. Only a completed cleanup earns the receipt.
    with suppress(BrokenPipeError):
        _commands(owner, clock, children, env)
    _receipt(receipt)
    with suppress(BrokenPipeError):
        print("clean", flush=True)
    select.select([owner], [], [])


def _commands(owner: int, clock: IMonotonicClock, children: IChildProcesses, env: ChildEnv) -> None:
    print("ready", flush=True)
    started = False
    while True:
        ready = select.select([owner, 0], [], [])[0]
        if owner in ready:
            break
        line = sys.stdin.buffer.readline()
        if not line or line == b"finish\n":
            break
        if line == b"start\n" and not started:
            started = True
            print("started", flush=True)
            continue
        if not started:
            break
        try:
            result = _run(owner, clock, children, env, **json.loads(line))
        except (OSError, ValueError):
            if not _reap():
                _kill_children()
                os._exit(2)
            print("failed", flush=True)
            break
        print(json.dumps(asdict(result)), flush=True)


if __name__ == "__main__":
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    if len(sys.argv) == 1:
        _enable()
    else:
        # The inherited owner fd may be above select's FD_SETSIZE.
        owner_fd = int(sys.argv[1])
        if owner_fd != 3:
            os.dup2(owner_fd, 3, inheritable=False)
            os.close(owner_fd)
        clock = SystemMonotonicClock()
        # Only the profile's names travel on argv. Values come from the filtered launch environment.
        env = AllowlistedEnv.of(sys.argv[3:]).tool().for_check()
        _serve(3, Path(sys.argv[2]), clock, SubprocessChildProcesses(clock), env)
