"""A shell graph is an explicit opt-in, even when the entry itself is an agent."""

from datetime import UTC, datetime

from winter_fleet.foundation.node_steps import Executor, JudgedBy, SessionMode
from winter_fleet.hub.domain.chunk.model import Chunk
from winter_fleet.hub.domain.execution.eligibility import EligibilityCheck
from winter_fleet.hub.domain.graph.model import RESERVED_ESCALATE, RESERVED_TERMINAL, Edge, Graph, Node
from winter_fleet.hub.domain.runners.registration import RunnerCapability

_NOW = datetime(2026, 12, 12, tzinfo=UTC)
_CHUNK = Chunk(chunk_id="ch", graph_id="gr", work_refs=[], minted_at=_NOW, default_harnesses=["needed"])


def _node(name: str) -> Node:
    return Node(
        node_id=name,
        graph_id="gr",
        name=name,
        executor=Executor.HUB if name == "hub" else Executor.RUNNER,
        prompt=None,
        checks=[],
        produces=[],
        session=SessionMode.RESUME,
        judged_by=JudgedBy.WORKER,
        retries_max=None,
        retries_exhausted=None,
        mode="shell" if name == "check" else None,
    )


def test_only_reachable_agents_require_models_across_shell_and_hub_cycles() -> None:
    shell, hub, agent = _node("check"), _node("hub"), _node("agent")
    graph = Graph(
        "gr",
        "checks",
        "check",
        [shell, hub, agent],
        [Edge("check", "pass", "hub"), Edge("hub", "retry", "check"), Edge("hub", "go", "agent")],
        _NOW,
    )
    assert not EligibilityCheck(_CHUNK, graph, shell, (), shell_checks=True).eligible
    assert not EligibilityCheck(_CHUNK, graph, shell, [RunnerCapability("other")], shell_checks=True).eligible
    supported = [RunnerCapability("needed")]
    assert EligibilityCheck(_CHUNK, graph, shell, supported, shell_checks=True).eligible
    assert not EligibilityCheck(_CHUNK, graph, agent, supported).eligible
    assert EligibilityCheck(_CHUNK, graph, agent, supported, shell_checks=True).eligible


def test_empty_snapshot_only_for_opted_in_shell_and_stops_at_boundaries() -> None:
    shell = _node("check")
    graph = Graph(
        "gr",
        "checks",
        "check",
        [shell, _node("other"), _node(RESERVED_TERMINAL), _node(RESERVED_ESCALATE)],
        [
            Edge("check", "go", "other", target_graph="other"),
            Edge("check", "stop", RESERVED_TERMINAL),
            Edge("check", "fail", RESERVED_ESCALATE),
        ],
        _NOW,
    )
    assert not EligibilityCheck(_CHUNK, graph, shell, ()).eligible
    assert EligibilityCheck(_CHUNK, graph, shell, (), shell_checks=True).eligible
