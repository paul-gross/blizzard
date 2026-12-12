"""Observe an orphaned supervisor by its exact kernel identity and lease-local cleanup proof."""

import os
import stat
from pathlib import Path
from typing import Literal


def check_cleanup(
    pid: int, boot_id: str, start_ticks: int, receipt_path: Path
) -> Literal["running", "clean", "unproven"]:
    try:
        if Path("/proc/sys/kernel/random/boot_id").read_text().strip() == boot_id:
            fields = Path(f"/proc/{pid}/stat").read_bytes().rsplit(b")", 1)[1].split()
            if fields[0] not in (b"Z", b"X") and int(fields[19]) == start_ticks:
                return "running"
    except FileNotFoundError:
        pass  # Already exited.
    except (OSError, IndexError, ValueError):
        return "unproven"
    try:
        fd = os.open(receipt_path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as receipt:
            if stat.S_ISREG(os.fstat(fd).st_mode) and receipt.read(7) == b"clean\n":
                return "clean"
    except OSError:
        return "unproven"
    return "unproven"
