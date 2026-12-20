"""Linux process and pipe adapter. Only the runner holds the control pipe's writer."""

from __future__ import annotations

import os
import select
import sys
import threading
from contextlib import suppress
from functools import cached_property
from pathlib import Path
from types import TracebackType
from typing import Literal, Self

from winter_fleet.foundation.clock import IMonotonicClock
from winter_fleet.runner.process.check_supervisor import CleanupUnproven, ICheckChannel
from winter_fleet.runner.process.child_env import AllowlistedEnv, IToolProfile
from winter_fleet.runner.process.child_processes import IChildProcesses, Stream
from winter_fleet.runner.process.internal.linux_check_recovery import check_cleanup

_WORKER = (sys.executable, "-I", "-m", "winter_fleet.runner.process.internal.check_worker")


class LinuxCheckSupervision:
    def __init__(self, children: IChildProcesses, clock: IMonotonicClock) -> None:
        self._children = children
        self._clock = clock

    @cached_property
    def _available(self) -> bool:
        return self._probe()

    def _probe(self) -> bool:
        # Never turn the runner itself into a subreaper.
        try:
            probe = self._children.run(_WORKER, cwd=None, env=AllowlistedEnv.of(()).tool(), timeout=5)
            return probe.exit_code == 0
        except OSError:
            return False

    def supported(self) -> bool:
        return self._available

    def channel(self, receipt: Path, profile: IToolProfile) -> ICheckChannel:
        return LinuxCheckChannel(receipt, profile, self._clock, self._children)

    def cleanup(
        self, pid: int, boot_id: str, start_ticks: int, receipt: Path
    ) -> Literal["running", "clean", "unproven"]:
        return check_cleanup(pid, boot_id, start_ticks, receipt)


class LinuxCheckChannel:
    """One subprocess and control pipe for an attempt."""

    def __init__(
        self, receipt_path: Path, profile: IToolProfile, clock: IMonotonicClock, children: IChildProcesses
    ) -> None:
        self._children = children
        self.receipt = receipt_path.absolute()
        self._profile = profile
        self._clock = clock
        self._lock = threading.Lock()
        self._writer: int | None = None

    def __enter__(self) -> Self:
        self.receipt.parent.mkdir(parents=True, exist_ok=True)
        if self.receipt.exists():
            raise FileExistsError("check cleanup receipt already exists")
        reader, writer = os.pipe()
        try:
            env = self._profile.current().for_check()
            self._child = self._children.spawn(
                [*_WORKER, str(reader), str(self.receipt), *env.variables],
                cwd=None,
                env=env,
                pass_fds=(reader,),
                stdin=Stream.PIPE,
                stdout=Stream.PIPE,
            )
        except BaseException:
            os.close(writer)
            raise
        finally:
            os.close(reader)
        self._writer = writer
        try:
            self.pid = self._child.pid
            self.boot_id = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
            self.start_ticks = int(Path(f"/proc/{self.pid}/stat").read_text().rsplit(")", 1)[1].split()[19])
            if self._read(5) != b"ready\n":
                raise RuntimeError("check supervisor unavailable")
            return self
        except BaseException:
            self.cancel()
            self._close()
            raise

    def request(self, line: bytes, timeout: float, cancel: threading.Event | None = None) -> bytes:
        assert self._child.stdin
        if self._writer is None:
            raise RuntimeError("check supervisor closed")
        self._child.stdin.write(line + b"\n")
        self._child.stdin.flush()
        return self._read(timeout, cancel)

    def _read(self, timeout: float, cancel: threading.Event | None = None) -> bytes:
        stream = self._child.stdout
        assert stream
        deadline = self._clock.monotonic() + timeout
        poll = select.poll()
        poll.register(stream, select.POLLIN)
        while self._clock.monotonic() < deadline:
            if cancel and cancel.is_set():
                self.cancel()
                raise RuntimeError("check cancelled")
            if poll.poll(50):
                return stream.readline()
        self.cancel()
        raise RuntimeError("check supervisor unresponsive")

    def command_active(self) -> bool:
        try:
            return bool(Path(f"/proc/{self.pid}/task/{self.pid}/children").read_bytes().strip())
        except OSError:
            return False

    def directory_identity(self, cwd: Path) -> tuple[int, int]:
        info = cwd.stat()
        return info.st_dev, info.st_ino

    def cleaned(self) -> bool:
        return self.receipt.is_file()

    def cancel(self) -> None:
        with self._lock:
            if self._writer is not None:
                os.close(self._writer)
                self._writer = None

    def _close(self) -> None:
        # Cancellation may have raced a large reply. Closing the reader unblocks
        # the worker's write so it can persist its receipt before we wait.
        assert self._child.stdin and self._child.stdout
        self._child.stdout.close()
        with suppress(BrokenPipeError):
            self._child.stdin.close()
        if self._child.wait(timeout=9) is None:
            raise CleanupUnproven("check supervisor still running")

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None
    ) -> None:
        self.cancel()
        self._close()
        if not self.cleaned():
            raise CleanupUnproven("missing check cleanup receipt")
