"""Commit a write between two statements of a read, deterministically: the read pauses on a worker thread after the
statement a test names, the write commits on the test's own thread, then the read goes on."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from threading import Event, current_thread, main_thread

from sqlalchemy import Engine, event


def read_straddling[R](engine: Engine, read: Callable[[], R], *, after: str, write: Callable[[], object]) -> R:
    """``read``'s answer when ``write`` commits right after its first ``SELECT`` whose text holds ``after``."""
    reached, proceed = Event(), Event()

    def pause(
        conn: object, cursor: object, statement: str, parameters: object, context: object, executemany: object
    ) -> None:
        flat = " ".join(statement.split())
        wanted = flat.upper().startswith("SELECT") and after in flat
        if current_thread() is not main_thread() and wanted and not reached.is_set():
            reached.set()
            assert proceed.wait(timeout=10)

    event.listen(engine, "after_cursor_execute", pause)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(read)
            try:
                assert reached.wait(timeout=10), f"the read ran no SELECT holding {after!r}"
                write()
            finally:
                proceed.set()
            return future.result(timeout=10)
    finally:
        event.remove(engine, "after_cursor_execute", pause)
