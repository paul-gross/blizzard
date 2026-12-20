"""Chunk release — see ``blizzard-context:/domain/execution/recovery.md`` §Release."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.chunk.model import Chunk, ChunkFacts, ChunkVerb, RouteReleaseCause
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.route import IWriteChunkRouteRepository
from winter_fleet.hub.domain.execution.auth.route import ROUTE_TOKEN_ENFORCE, RouteToken
from winter_fleet.hub.domain.execution.detach import releasable_by
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions
from winter_fleet.hub.domain.runners.route import Route


class ReleaseRefusalKind(StrEnum):
    """Why :func:`refuse_release` refuses."""

    #: The caller does not hold the chunk's live route.
    NOT_HOLDER = "not-holder"
    #: The chunk's derived status is not one :attr:`ChunkVerb.RELEASE` is legal from.
    NOT_RUNNING = "not-running"
    STALE_EPOCH = "stale-epoch"
    MOVED_ROUTE = "moved-route"
    CHANGED_BINDING = "changed-binding"
    COMPLETE_BINDING = "complete-binding"


_RELEASE_DETAILS = {
    ReleaseRefusalKind.NOT_HOLDER: "release refused: not-holder",
    ReleaseRefusalKind.NOT_RUNNING: "release refused: not-running",
    ReleaseRefusalKind.STALE_EPOCH: "release refused: stale",
    ReleaseRefusalKind.MOVED_ROUTE: "route observation changed",
    ReleaseRefusalKind.CHANGED_BINDING: "route observation changed",
    ReleaseRefusalKind.COMPLETE_BINDING: "route observation changed",
}
_INCOMPLETE_DETAILS = {
    ReleaseRefusalKind.NOT_HOLDER: "route not held",
    ReleaseRefusalKind.NOT_RUNNING: "recovery refused",
    ReleaseRefusalKind.STALE_EPOCH: "stale epoch",
    ReleaseRefusalKind.MOVED_ROUTE: "binding observation changed",
    ReleaseRefusalKind.CHANGED_BINDING: "binding observation changed",
    ReleaseRefusalKind.COMPLETE_BINDING: "binding observation changed",
}
_DORMANT_DETAILS = {
    ReleaseRefusalKind.NOT_HOLDER: "route not held",
    ReleaseRefusalKind.NOT_RUNNING: "recovery refused",
    ReleaseRefusalKind.STALE_EPOCH: "binding observation changed",
    ReleaseRefusalKind.MOVED_ROUTE: "binding observation changed",
    ReleaseRefusalKind.CHANGED_BINDING: "binding observation changed",
    ReleaseRefusalKind.COMPLETE_BINDING: "binding observation changed",
}


class ReleaseRefused(Exception):
    """A release the model refused, or whose route token did not match the live route."""

    def __init__(self, chunk_id: str, kind: ReleaseRefusalKind, detail: str) -> None:
        super().__init__(f"chunk {chunk_id}: {detail}")
        self.chunk_id = chunk_id
        self.kind = kind


@domain_model
@dataclass(frozen=True)
class ObservedBinding:
    """A recovery caller's observed route and unordered environment binding."""

    route_id: str
    workspace_id: str
    environment_ids: frozenset[str]

    def matches(self, route: Route) -> bool:
        return (
            self.route_id == route.route_id
            and self.workspace_id == route.workspace_id
            and self.environment_ids == frozenset(route.environment_ids)
        )


def refuse_release(
    route: Route | None,
    facts: ChunkFacts,
    *,
    runner_id: str,
    epoch: int,
    verb: ChunkVerb = ChunkVerb.RELEASE,
    expected_route_id: str | None = None,
    observed_binding: ObservedBinding | None = None,
    local_environment_ids: frozenset[str] = frozenset(),
    local_workspace_ids: frozenset[str | None] = frozenset(),
) -> ReleaseRefusalKind | None:
    """Decide release against loaded facts, in holder, eligibility, epoch, binding order."""
    status = facts.status()
    recovery = verb != ChunkVerb.RELEASE
    if (
        route is None
        or route.runner_id != runner_id
        or (not recovery and not releasable_by(route, status, runner_id=runner_id))
    ):
        return ReleaseRefusalKind.NOT_HOLDER
    if not facts.admits(verb) or (
        recovery and (facts.open_pause() is not None or facts.current_visit_decision() is not None)
    ):
        return ReleaseRefusalKind.NOT_RUNNING
    if epoch != (facts.latest_epoch() or 0):
        return ReleaseRefusalKind.STALE_EPOCH
    if expected_route_id is not None and route.route_id != expected_route_id:
        return ReleaseRefusalKind.MOVED_ROUTE
    if observed_binding is not None and not observed_binding.matches(route):
        return ReleaseRefusalKind.CHANGED_BINDING
    route_workspace_ids: frozenset[str | None] = frozenset([route.workspace_id])
    if verb == ChunkVerb.RELEASE_INCOMPLETE_BINDING and (
        frozenset(route.environment_ids) == local_environment_ids and local_workspace_ids == route_workspace_ids
    ):
        return ReleaseRefusalKind.COMPLETE_BINDING
    return None


class ReleaseService:
    """Give a chunk's route back at its holder's own request."""

    def __init__(
        self,
        *,
        route: IWriteChunkRouteRepository,
        facts: IReadChunkFactsRepository,
        transactions: IHubTransactions,
        clock: IClock,
    ) -> None:
        self._route = route
        self._facts = facts
        self._transactions = transactions
        self._clock = clock

    def release(
        self,
        chunk: Chunk,
        *,
        runner_id: str,
        epoch: int,
        route_token: str | None,
        reason: str,
        route_token_mode: str,
        expected_route_id: str | None = None,
    ) -> int:
        """Release ``chunk``'s live route for ``runner_id``, recording ``reason``.

        Raises :class:`ReleaseRefused` on a route token the live route does not match (under
        ``enforce``) or a refusal :func:`refuse_release` decides. Returns the freshly-written
        ``route_released.id``."""
        with self._transactions.begin() as unit:
            transaction = unit.lock_chunks([chunk.chunk_id])
            route = self._route.route_of(chunk.chunk_id, transaction=transaction)
            facts = ChunkFacts.or_default(self._facts.load_facts(chunk.chunk_id, transaction=transaction))
            token_rejection = RouteToken(
                facts=facts,
                presented=route_token,
                submission_runner_id=runner_id,
                route_runner_id=route.runner_id if route is not None else None,
            ).rejection(mode=route_token_mode)
            if token_rejection is not None:
                raise ReleaseRefused(chunk.chunk_id, ReleaseRefusalKind.NOT_HOLDER, token_rejection)
            refusal = refuse_release(
                route, facts, runner_id=runner_id, epoch=epoch, expected_route_id=expected_route_id
            )
            if refusal is not None:
                raise ReleaseRefused(chunk.chunk_id, refusal, _RELEASE_DETAILS[refusal])
            return self._route.record_route_released(
                chunk.chunk_id,
                at=self._clock.now(),
                cause=RouteReleaseCause.RELEASE,
                reason=reason,
                transaction=transaction,
            )

    def release_incomplete_binding(
        self,
        chunk: Chunk,
        *,
        runner_id: str,
        epoch: int,
        route_token: str,
        route_id: str,
        workspace_id: str,
        environment_ids: list[str],
        local_environment_ids: list[str],
        local_workspace_ids: list[str | None],
    ) -> int:
        """Release only the exact mismatched route observed by its holder."""
        with self._transactions.begin() as unit:
            transaction = unit.lock_chunks([chunk.chunk_id])
            route = self._route.route_of(chunk.chunk_id, transaction=transaction)
            facts = ChunkFacts.or_default(self._facts.load_facts(chunk.chunk_id, transaction=transaction))
            token_rejection = RouteToken(
                facts=facts,
                presented=route_token,
                submission_runner_id=runner_id,
                route_runner_id=route.runner_id if route is not None else None,
            ).rejection(mode=ROUTE_TOKEN_ENFORCE)
            if token_rejection is not None:
                raise ReleaseRefused(chunk.chunk_id, ReleaseRefusalKind.NOT_HOLDER, "route not held")
            refusal = refuse_release(
                route,
                facts,
                runner_id=runner_id,
                epoch=epoch,
                verb=ChunkVerb.RELEASE_INCOMPLETE_BINDING,
                observed_binding=ObservedBinding(route_id, workspace_id, frozenset(environment_ids)),
                local_environment_ids=frozenset(local_environment_ids),
                local_workspace_ids=frozenset(local_workspace_ids),
            )
            if refusal is not None:
                detail = _INCOMPLETE_DETAILS[refusal]
                raise ReleaseRefused(chunk.chunk_id, refusal, detail)
            return self._route.record_route_released(
                chunk.chunk_id,
                at=self._clock.now(),
                cause=RouteReleaseCause.RELEASE,
                reason="incomplete-binding",
                transaction=transaction,
            )

    def release_active_dormant(
        self,
        chunk: Chunk,
        *,
        runner_id: str,
        epoch: int,
        route_id: str,
        workspace_id: str,
        environment_ids: list[str],
    ) -> int:
        """Release only the holder's observed running route, without changing its token."""
        with self._transactions.begin() as unit:
            transaction = unit.lock_chunks([chunk.chunk_id])
            route = self._route.route_of(chunk.chunk_id, transaction=transaction)
            facts = ChunkFacts.or_default(self._facts.load_facts(chunk.chunk_id, transaction=transaction))
            refusal = refuse_release(
                route,
                facts,
                runner_id=runner_id,
                epoch=epoch,
                verb=ChunkVerb.RELEASE_ACTIVE_DORMANT,
                observed_binding=ObservedBinding(route_id, workspace_id, frozenset(environment_ids)),
            )
            if refusal is not None:
                detail = _DORMANT_DETAILS[refusal]
                raise ReleaseRefused(chunk.chunk_id, refusal, detail)
            return self._route.record_route_released(
                chunk.chunk_id,
                at=self._clock.now(),
                cause=RouteReleaseCause.RELEASE,
                reason="active-dormant",
                transaction=transaction,
            )
