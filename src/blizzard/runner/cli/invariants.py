"""The offline half of ``dev check-invariants`` for a stopped runner store, over the runner's local root."""

from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import cast

import click

from blizzard.cli.config_inputs import packaged_flag_registry, strict_config
from blizzard.foundation.invariants import Violation
from blizzard.runner.cli.local_root import local_root
from blizzard.runner.config import RunnerConfig
from blizzard.runner.config_table import ConfigError
from blizzard.runner.host_config import HostConfig
from blizzard.runner.status.invariants import IRunnerInvariantChecker


def load(directory: str) -> RunnerConfig:
    """The host directory's own view of its config; a refused one is a ``ClickException``, raised before any store
    opens."""
    try:
        host = HostConfig.load_for_store(
            Path(directory), flag_registry=packaged_flag_registry(), strict=strict_config()
        )
    except ConfigError as exc:
        raise click.ClickException(str(exc)) from exc
    return host.host_view()


@contextmanager
def open_check(config: RunnerConfig, *, after_recovery: bool) -> Generator[Callable[[], list[Violation]]]:
    """Open ``config``'s store; yield the check over it. The store is closed as the block ends."""
    with local_root(
        config, owner="dev check-invariants", collaborators={"checker": IRunnerInvariantChecker}
    ) as resolved:
        checker = cast("IRunnerInvariantChecker", resolved["checker"])
        yield partial(checker.run, after_recovery=after_recovery)
