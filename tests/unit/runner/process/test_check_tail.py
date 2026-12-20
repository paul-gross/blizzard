"""Byte boundaries apply before replacement decoding, per stream."""

import pytest

from winter_fleet.runner.process.check_tail import CapturedStream, CheckTail


@pytest.mark.parametrize("size", [8191, 8192, 8193])
def test_limit(size: int) -> None:
    out, err = CheckTail(), CheckTail()
    out.append(b"a" * (size - 1))
    out.append(b"!")
    err.append(b"\xff")
    assert out.capture() == CapturedStream("a" * min(size - 1, 8191) + "!", size > 8192)
    assert err.capture() == CapturedStream("\ufffd", False)


def test_decode_only_after_suffix_and_after_last_read() -> None:
    tail = CheckTail()
    tail.append(b"\xe2\x82")
    tail.append(b"\xac")
    assert tail.capture() == CapturedStream("€", False)
    tail.append(b"x" * 8190)
    assert tail.capture() == CapturedStream("\ufffd\ufffd" + "x" * 8190, True)
