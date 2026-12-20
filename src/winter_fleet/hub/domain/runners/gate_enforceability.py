"""Which of a runner's configured gates cannot park a chunk.

A runner's gate set covers only agent steps, and the hub never enforces it. Nothing here is stored:
the flag is derived on every read from the tenant's current graphs, so a graph that gains the node later clears it. A
flagged gate is never refused — it is only reported."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Protocol

from winter_fleet.foundation.gate_enforceability import UnenforceableGateReason
from winter_fleet.foundation.node_steps import Executor, RunnerMode
from winter_fleet.foundation.roles import domain_model


class INodeExecution(Protocol):
    @property
    def executor(self) -> Executor: ...

    @property
    def mode(self) -> RunnerMode | None: ...


@domain_model
@dataclass(frozen=True)
class UnenforceableGate:
    """One gate flagged as not enforceable, and why."""

    node: str
    reason: UnenforceableGateReason


def flag_unenforceable_gates(
    gates: Collection[str], executors_by_node: Mapping[str, Collection[INodeExecution]]
) -> list[UnenforceableGate]:
    """The gates no non-retired graph runs as an agent step, in the order given.

    Any agent occurrence makes a name enforceable, even if other graphs run it on the hub or in shell mode."""
    flagged: list[UnenforceableGate] = []
    for gate in gates:
        executors = executors_by_node.get(gate)
        if not executors:
            flagged.append(UnenforceableGate(gate, UnenforceableGateReason.UNKNOWN_NODE))
            continue
        runner_modes = {e.mode for e in executors if e.executor is Executor.RUNNER}
        if not runner_modes:
            flagged.append(UnenforceableGate(gate, UnenforceableGateReason.HUB_EXECUTED))
        elif runner_modes == {"shell"}:
            flagged.append(UnenforceableGate(gate, UnenforceableGateReason.SHELL_EXECUTED))
    return flagged
