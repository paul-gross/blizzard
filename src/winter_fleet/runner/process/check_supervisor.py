"""Attempt-scoped check protocol, independent of the supervisor's process transport."""

from __future__ import annotations

import json
from pathlib import Path
from threading import Event
from types import TracebackType
from typing import Literal, Protocol, Self

from winter_fleet.runner.process.check_tail import CapturedExit, CapturedStream
from winter_fleet.runner.process.child_env import IToolProfile


class CleanupUnproven(RuntimeError):
    """Quarantine the binding: the supervisor could not prove it reaped every descendant."""


class ICheckChannel(Protocol):
    """The attempt's identity, request/reply transport and independent cancellation line."""

    pid: int
    boot_id: str
    start_ticks: int
    receipt: Path

    def __enter__(self) -> Self: ...
    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None
    ) -> None: ...
    def request(self, line: bytes, timeout: float, cancel: Event | None = None) -> bytes: ...
    def directory_identity(self, cwd: Path) -> tuple[int, int]: ...
    def command_active(self) -> bool: ...
    def cleaned(self) -> bool: ...
    def cancel(self) -> None: ...


class ICheckSupervision(Protocol):
    """The host's check capability, attempt transport and restart observer."""

    def supported(self) -> bool: ...
    def channel(self, receipt: Path, profile: IToolProfile) -> ICheckChannel: ...
    def cleanup(
        self, pid: int, boot_id: str, start_ticks: int, receipt: Path
    ) -> Literal["running", "clean", "unproven"]: ...


class CheckSupervisor:
    """Enter behind the barrier; persist identity, start, finish, submit, then exit."""

    def __init__(self, channel: ICheckChannel) -> None:
        self._channel = channel
        self.receipt = self._channel.receipt
        self._started = False
        self._finished = False

    def __enter__(self) -> Self:
        channel = self._channel.__enter__()
        self.pid = channel.pid
        self.boot_id = channel.boot_id
        self.start_ticks = channel.start_ticks
        return self

    def command_active(self) -> bool:
        return self._channel.command_active()

    def start(self) -> None:
        if self._started or self._finished:
            raise RuntimeError("check already started")
        if self._channel.request(b"start", 5) != b"started\n":
            raise RuntimeError("check start failed")
        self._started = True

    def run(
        self,
        cwd: Path,
        command: str,
        timeout_seconds: float,
        cancel: Event,
        identity: tuple[int, int] | None = None,
    ) -> CapturedExit:
        if not self._started or self._finished or cancel.is_set():
            raise RuntimeError("check not authorized")
        device, inode = identity or self._channel.directory_identity(cwd)
        request = {"cwd": str(cwd), "device": device, "inode": inode, "command": command, "timeout": timeout_seconds}
        line = self._channel.request(json.dumps(request).encode(), timeout_seconds + 9, cancel)
        if not line:
            self.cancel()
            raise CleanupUnproven("check supervisor lost")
        if line == b"failed\n":
            self.cancel()
            raise RuntimeError("check spawn or capture failed")
        result = json.loads(line)
        return CapturedExit(
            result["exit_code"],
            result["timed_out"],
            CapturedStream(**result["stdout"]),
            CapturedStream(**result["stderr"]),
        )

    def finish(self) -> None:
        if not self._finished:
            if self._channel.request(b"finish", 8) != b"clean\n" or not self._channel.cleaned():
                raise CleanupUnproven("missing check cleanup receipt")
            self._finished = True

    def cancel(self) -> None:
        self._channel.cancel()

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None
    ) -> None:
        self._channel.__exit__(exc_type, exc, traceback)
