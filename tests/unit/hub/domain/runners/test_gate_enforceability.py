"""Which of a runner's gates can never be enforced — the classification rule (unit tier)."""

from __future__ import annotations

from winter_fleet.foundation.gate_enforceability import UnenforceableGateReason
from winter_fleet.foundation.node_steps import Executor
from winter_fleet.hub.domain.graph.model import NodeExecution
from winter_fleet.hub.domain.runners.gate_enforceability import UnenforceableGate, flag_unenforceable_gates

_HUB = NodeExecution(Executor.HUB)
_AGENT = NodeExecution(Executor.RUNNER)
_SHELL = NodeExecution(Executor.RUNNER, "shell")
_EXECUTORS = {
    "build": frozenset({_AGENT}),
    "deliver": frozenset({_HUB}),
    "mixed": frozenset({_HUB, _AGENT}),
    "verify": frozenset({_SHELL}),
    "shell-and-hub": frozenset({_SHELL, _HUB}),
    "shell-and-agent": frozenset({_SHELL, NodeExecution(Executor.RUNNER, "agent")}),
}


def test_a_gate_on_a_runner_node_is_enforceable() -> None:
    assert flag_unenforceable_gates(["build"], _EXECUTORS) == []


def test_a_gate_on_a_hub_only_node_is_flagged_hub_executed() -> None:
    assert flag_unenforceable_gates(["deliver"], _EXECUTORS) == [
        UnenforceableGate("deliver", UnenforceableGateReason.HUB_EXECUTED)
    ]


def test_a_gate_on_no_node_is_flagged_unknown_node() -> None:
    assert flag_unenforceable_gates(["no-such-node"], _EXECUTORS) == [
        UnenforceableGate("no-such-node", UnenforceableGateReason.UNKNOWN_NODE)
    ]


def test_a_node_with_mixed_executors_is_enforceable() -> None:
    assert flag_unenforceable_gates(["mixed", "shell-and-agent"], _EXECUTORS) == []


def test_shell_steps_cannot_enforce_a_gate_even_when_the_hub_shares_the_name() -> None:
    assert flag_unenforceable_gates(["verify", "shell-and-hub"], _EXECUTORS) == [
        UnenforceableGate("verify", UnenforceableGateReason.SHELL_EXECUTED),
        UnenforceableGate("shell-and-hub", UnenforceableGateReason.SHELL_EXECUTED),
    ]


def test_flags_keep_the_order_the_gates_were_given_in() -> None:
    flagged = flag_unenforceable_gates(["no-such-node", "build", "deliver"], _EXECUTORS)
    assert [g.node for g in flagged] == ["no-such-node", "deliver"]
