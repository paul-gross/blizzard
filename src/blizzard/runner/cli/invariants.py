"""The offline half of ``dev check-invariants`` for a stopped runner store, over the runner's local root."""

from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import contextmanager
from functools import partial
from typing import cast

from blizzard.foundation.invariants import Violation
from blizzard.runner.cli.local_root import local_root
from blizzard.runner.config import RunnerConfig
from blizzard.runner.status.invariants import IRunnerInvariantChecker


@contextmanager
def open_check(config: RunnerConfig, *, after_recovery: bool) -> Generator[Callable[[], list[Violation]]]:
    """Open ``config``'s store; yield the check over it. The store is closed as the block ends."""
    with local_root(
        config, owner="dev check-invariants", collaborators={"checker": IRunnerInvariantChecker}
    ) as resolved:
        checker = cast("IRunnerInvariantChecker", resolved["checker"])
        yield partial(checker.run, after_recovery=after_recovery)
