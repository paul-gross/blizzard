"""The invariant checker over an engine its caller owns (``bzh:invariant-checker``): builds the runner half
(``src/winter_fleet/runner/store/internal/invariants.py``) or the hub half
(``src/winter_fleet/hub/store/internal/invariants.py``) for a caller already holding the store open. It opens and closes
nothing."""

from __future__ import annotations

from sqlalchemy import Engine

from winter_fleet.foundation.clock import IClock, SystemClock
from winter_fleet.foundation.logging import get_logger
from winter_fleet.hub.composition import connections_for_engine
from winter_fleet.hub.store.internal.invariants import HubInvariants
from winter_fleet.hub.store.wiring import hub_invariant_checker
from winter_fleet.runner.process.internal.linux_process_probe import LinuxProcessProbe
from winter_fleet.runner.process.probe import IProcessProbe
from winter_fleet.runner.store.errors import RunnerStoreErrorFactory
from winter_fleet.runner.store.internal.invariants import RunnerInvariants
from winter_fleet.runner.store.scoped import RunnerStoreConnections
from winter_fleet.runner.store.wiring import build_runner_audit, runner_invariant_checker


def runner_invariants(engine: Engine, *, process: IProcessProbe | None = None) -> RunnerInvariants:
    """The runner half over ``engine``, reading through the host stores' runner audit; ``process`` defaults to the
    real ``/proc`` probe."""
    connections = RunnerStoreConnections(engine, RunnerStoreErrorFactory(get_logger("winter_fleet.tools.invariants")))
    return runner_invariant_checker(
        build_runner_audit(connections), process if process is not None else LinuxProcessProbe()
    )


def hub_invariants(engine: Engine, *, clock: IClock | None = None) -> HubInvariants:
    """The hub half over ``engine``, built by the store wiring's registered factory over the engine's connections."""
    return hub_invariant_checker(connections_for_engine(engine), clock if clock is not None else SystemClock())
