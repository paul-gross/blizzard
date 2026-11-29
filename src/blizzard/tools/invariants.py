"""The invariant checker over an engine its caller owns (``bzh:invariant-checker``): builds the runner half
(``src/blizzard/runner/store/internal/invariants.py``) or the hub half
(``src/blizzard/hub/store/internal/invariants.py``) for a caller already holding the store open. It opens and closes
nothing; ``blizzard dev check-invariants`` opens stopped stores through each daemon's own CLI root."""

from __future__ import annotations

from sqlalchemy import Engine

from blizzard.foundation.clock import IClock, SystemClock
from blizzard.foundation.logging import get_logger
from blizzard.hub.composition import connections_for_engine
from blizzard.hub.store.internal.invariants import HubInvariants
from blizzard.hub.store.wiring import hub_invariant_checker
from blizzard.runner.process.internal.linux_process_probe import LinuxProcessProbe
from blizzard.runner.process.probe import IProcessProbe
from blizzard.runner.store.errors import RunnerStoreErrorFactory
from blizzard.runner.store.internal.invariants import RunnerInvariants
from blizzard.runner.store.scoped import RunnerStoreConnections
from blizzard.runner.store.wiring import build_runner_audit, runner_invariant_checker


def runner_invariants(engine: Engine, *, process: IProcessProbe | None = None) -> RunnerInvariants:
    """The runner half over ``engine``, reading through the host stores' runner audit; ``process`` defaults to the
    real ``/proc`` probe."""
    connections = RunnerStoreConnections(engine, RunnerStoreErrorFactory(get_logger("blizzard.tools.invariants")))
    return runner_invariant_checker(
        build_runner_audit(connections), process if process is not None else LinuxProcessProbe()
    )


def hub_invariants(engine: Engine, *, clock: IClock | None = None) -> HubInvariants:
    """The hub half over ``engine``, built by the store wiring's registered factory over the engine's connections."""
    return hub_invariant_checker(connections_for_engine(engine), clock if clock is not None else SystemClock())
