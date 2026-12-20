"""Shell evidence is a byte suffix, decoded only once the stream has ended."""

from dataclasses import dataclass

from winter_fleet.foundation.check_report import STREAM_LIMIT as LIMIT
from winter_fleet.foundation.roles import domain_model


@domain_model
@dataclass(frozen=True)
class CapturedStream:
    text: str
    truncated: bool


@domain_model
@dataclass(frozen=True)
class CapturedExit:
    exit_code: int | None
    timed_out: bool
    stdout: CapturedStream
    stderr: CapturedStream


class CheckTail:
    def __init__(self) -> None:
        self._suffix = b""
        self._truncated = False

    def append(self, chunk: bytes) -> None:
        self._truncated |= len(self._suffix) + len(chunk) > LIMIT
        self._suffix = chunk[-LIMIT:] if len(chunk) >= LIMIT else (self._suffix + chunk)[-LIMIT:]

    def capture(self) -> CapturedStream:
        return CapturedStream(self._suffix.decode("utf-8", errors="replace"), self._truncated)
