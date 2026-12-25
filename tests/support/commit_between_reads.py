"""Commit a fact on another connection just before a matching read runs — the straddle a one-snapshot read survives."""

from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Engine, event


@dataclass
class CommitBefore:
    """Whether the hooked commit has landed."""

    committed: bool = False


@contextmanager
def commit_before(
    engine: Engine, matches: Callable[[str], bool], commit: Callable[[], None]
) -> Generator[CommitBefore]:
    """Run ``commit`` once, on its own connection, just before the first statement ``matches`` selects executes."""
    hook = CommitBefore()
    running = False

    def before(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        nonlocal running
        if hook.committed or running or not matches(statement):
            return
        running = True
        try:
            commit()
        finally:
            running = False
        hook.committed = True

    event.listen(engine, "before_cursor_execute", before)
    try:
        yield hook
    finally:
        event.remove(engine, "before_cursor_execute", before)
