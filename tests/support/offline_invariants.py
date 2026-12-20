"""Both offline halves of ``dev check-invariants`` over configs a test already holds, composed as the command does."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import ExitStack

from tests.support.config_inputs import hub_local_inputs
from winter_fleet.foundation.invariants import Violation
from winter_fleet.hub.cli import invariants as hub_half
from winter_fleet.hub.config import HubConfig
from winter_fleet.runner.cli import invariants as runner_half
from winter_fleet.runner.config import RunnerConfig


def offline_violations(
    *, runner: RunnerConfig | None = None, hub: HubConfig | None = None, after_recovery: bool = False
) -> list[Violation]:
    """Every breach in the named stores, the runner's first; ``after_recovery`` reaches the runner half alone."""
    with ExitStack() as roots:
        checks: list[Callable[[], list[Violation]]] = []
        if runner is not None:
            checks.append(roots.enter_context(runner_half.open_check(runner, after_recovery=after_recovery)))
        if hub is not None:
            checks.append(roots.enter_context(hub_half.open_check(hub, hub_local_inputs())))
        return [violation for check in checks for violation in check()]
