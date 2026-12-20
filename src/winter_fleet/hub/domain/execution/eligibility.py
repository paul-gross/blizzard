"""Capability-matched acquisition (``bzh:domain-core``, ``bzh:domain-takes-objects``).
A statically-reachable **runner-owned session lineage** is every :class:`EffectiveSession`
a runner agent along the graph from a given node could resolve to. Shell work alone needs no binding; one
unsatisfied lineage anywhere makes the whole snapshot ineligible — this module answers
only that yes/no, never what to do with a ``False``."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from winter_fleet.foundation.model_support import model_supported
from winter_fleet.foundation.node_steps import TIER_PREFIX, Executor
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.chunk.model import Chunk
from winter_fleet.hub.domain.execution.envelope import EffectiveSession
from winter_fleet.hub.domain.graph.model import RESERVED_TERMINAL, Graph, Node
from winter_fleet.hub.domain.runners.registration import RunnerCapability, RunnerRegistration
from winter_fleet.hub.domain.runners.route import Route


def compatible_shell_holder(route: Route | None, registration: RunnerRegistration | None, runner_id: str) -> bool:
    """Neither a new registration nor a past opt-in suffices alone."""
    return (
        route is not None
        and route.runner_id == runner_id
        and route.shell_checks
        and registration is not None
        and registration.shell_checks
        and registration.version_refusal is None
    )


def requires_shell(graph: Graph) -> bool:
    """Support is graph-wide, even when the current agent cannot reach a shell."""
    return any(node.mode == "shell" for node in graph.nodes)


@domain_model
@dataclass(frozen=True)
class EligibilityCheck:
    """Whether ``capabilities`` can execute every runner-owned session lineage statically
    reachable from ``node`` — a pure predicate. ``node`` is
    already resolved by the caller; this walks forward from whatever it is handed."""

    chunk: Chunk
    graph: Graph
    node: Node
    capabilities: Sequence[RunnerCapability]
    shell_checks: bool = False

    @property
    def eligible(self) -> bool:
        return self._satisfies_every_reachable_lineage()

    def _satisfies_every_reachable_lineage(self) -> bool:
        if requires_shell(self.graph) and not self.shell_checks:
            return False
        if not self.capabilities and self.node.mode != "shell":
            return False
        return all(self._lineage_satisfied(runner_node) for runner_node in self._reachable_runner_nodes())

    @property
    def _available_capabilities(self) -> list[RunnerCapability]:  # ast-grep-ignore: bzh:property-delegates
        """Capabilities health has withdrawn from selection satisfy no
        lineage."""
        return [capability for capability in self.capabilities if capability.available]

    def _reachable_runner_nodes(self) -> list[Node]:
        """Every runner-owned node reached from :attr:`node`, DFS over the graph's edges,
        visiting each node id at most once (cycle-safe). A hub node is traversed through but
        contributes nothing itself; a cross-graph, escalating, or terminal edge ends its path there,
        evaluating nothing past it."""
        seen: set[str] = set()
        runner_nodes: list[Node] = []
        stack = [self.node]
        while stack:
            current = stack.pop()
            if current.node_id in seen:
                continue
            seen.add(current.node_id)
            if current.executor is Executor.RUNNER and current.mode != "shell":
                runner_nodes.append(current)
            for edge in self.graph.edges_from(current.node_id):
                if edge.target_graph is not None or edge.escalates or edge.to_node_name == RESERVED_TERMINAL:
                    continue
                target = self.graph.node_by_name(edge.to_node_name)
                if target is not None:
                    stack.append(target)
        return runner_nodes

    def _lineage_satisfied(self, node: Node) -> bool:
        """Whether some reported capability could serve ``node``'s effective session: a default
        one when the session names no harness, else one for a named harness — which, when the
        model pin is strict, must also carry a pinned model entry as a tier or supported model."""
        session = EffectiveSession.of(self.chunk, self.graph, node)
        available = self._available_capabilities
        if not session.harnesses:
            return any(capability.default for capability in available)
        strict = bool(session.model) and (
            len(session.harnesses) > 1 or any(tier.startswith(TIER_PREFIX) for tier in session.model)
        )
        for harness_id in session.harnesses:
            capability = next((c for c in available if c.harness_id == harness_id), None)
            if capability is None:
                continue
            if strict and not any(
                entry in capability.tiers or model_supported(entry, capability.supported_models)
                for entry in session.model
            ):
                continue
            return True
        return False
