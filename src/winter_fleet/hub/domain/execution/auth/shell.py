"""The live acquisition and attempt required for fresh shell work."""

from dataclasses import dataclass, field

from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.chunk.model import ChunkFacts
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.route import IReadChunkRouteRepository
from winter_fleet.hub.domain.execution.auth.route import ROUTE_TOKEN_ENFORCE, RouteToken
from winter_fleet.hub.domain.execution.claim import ClaimDeniedIncompatible
from winter_fleet.hub.domain.execution.completion import Landing, RefusedHandoff
from winter_fleet.hub.domain.execution.eligibility import compatible_shell_holder
from winter_fleet.hub.domain.graph.model import Graph, Node
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction
from winter_fleet.hub.domain.runners.registration import IReadRunnerRegistry, RunnerRegistration
from winter_fleet.hub.domain.runners.route import Route


class ShellNotHeld(Exception):
    """The caller does not hold this acquisition."""


class StaleCheckAttempt(Exception):
    """The shell attempt is no longer admitted."""


@domain_model
@dataclass(frozen=True)
class ShellAttempt:
    runner_id: str
    route_token: str | None = field(repr=False)
    lease_id: str | None
    epoch: int
    from_node_id: str

    def require_current(
        self,
        facts: ChunkFacts,
        graph: Graph | None,
        route: Route | None,
        registration: RunnerRegistration | None,
        *,
        owns_lease: bool,
    ) -> Node:
        token = RouteToken(facts, self.route_token, self.runner_id, route.runner_id if route else None)
        rejection = token.rejection(mode=ROUTE_TOKEN_ENFORCE)
        if rejection is not None:
            raise ShellNotHeld(rejection)
        node = facts.current_node(graph) if graph else None
        if (
            route is None
            or not route.shell_checks
            or node is None
            or node.mode != "shell"
            or node.node_id != self.from_node_id
            or facts.status() != ChunkStatus.RUNNING
            or facts.epoch_floor() != self.epoch
            or not owns_lease
        ):
            raise StaleCheckAttempt
        # Registration can recover without changing this acquisition or its admitted lease.
        if not compatible_shell_holder(route, registration, self.runner_id):
            raise ClaimDeniedIncompatible(chunk_id=route.chunk_id, runner_id=self.runner_id)
        return node


class ShellAdmission:
    """Read the holder and lease in the caller's locked plan or completion transaction."""

    def __init__(
        self, routes: IReadChunkRouteRepository, registry: IReadRunnerRegistry, facts: IReadChunkFactsRepository
    ) -> None:
        self._routes = routes
        self._registry = registry
        self._facts = facts

    def handoff_refusal(
        self, chunk_id: str, landing: Landing, node: Node, choice: str, tx: LockedTransaction
    ) -> RefusedHandoff | None:
        route = self._routes.route_of(chunk_id, transaction=tx) if landing.needs_shell_holder() else None
        compatible = route is not None and compatible_shell_holder(
            route, self._registry.get_runner(route.runner_id, transaction=tx), route.runner_id
        )
        return landing.refused_handoff(node, choice, compatible_holder=compatible)

    def admit(
        self, chunk_id: str, attempt: ShellAttempt, facts: ChunkFacts, graph: Graph | None, tx: LockedTransaction
    ) -> Node:
        route = self._routes.route_of(chunk_id, transaction=tx)
        registration = self._registry.get_runner(attempt.runner_id, transaction=tx)
        owns_lease = attempt.lease_id not in (None, "") and self._facts.owns_shell_lease(
            chunk_id, attempt.epoch, attempt.runner_id, attempt.lease_id, transaction=tx
        )
        return attempt.require_current(facts, graph, route, registration, owns_lease=owns_lease)
