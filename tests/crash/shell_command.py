"""A workspace check whose escaped child keeps the exclusion lock until reaped."""

import fcntl
import os
import signal
import sys
import time
from pathlib import Path


def main(root: Path, epoch: str, slug: str, hold: str) -> None:
    with (root / "launches").open("a") as launches:
        launches.write(f"{epoch}:{slug}\n")
    with (root / "tree.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            (root / "overlap").touch()
            raise
        if hold == "hold":
            if os.fork() == 0:
                os.setsid()
                signal.signal(signal.SIGTERM, signal.SIG_IGN)
                (root / "escaped").write_text(str(os.getpid()))
            time.sleep(60)
        print(f"{epoch}:{slug}")


if __name__ == "__main__":
    main(Path(sys.argv[1]), *sys.argv[2:])
