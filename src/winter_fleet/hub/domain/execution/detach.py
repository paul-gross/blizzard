"""Chunk detach — the operator's forcible release of a chunk from its runner.

Stamps one fact, ``route.released``, so the chunk re-derives ``ready`` at its current
node; facts append, status derives (``bzh:facts-not-status``). It writes no
``requeue.recorded`` fact, so it supersedes no escalation and bumps no epoch — pinned by
tests/unit/hub/domain/chunk/test_model_status_derivation.py::test_detached_route_with_an_open_escalation_still_derives_needs_human."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from winter_fleet.foundation.chunk_status import TERMINAL_STATUSES, ChunkStatus
from winter_fleet.foundation.clock import IClock
from winter_fleet.hub.domain.accountability.model import Actor, chunk_act
from winter_fleet.hub.domain.accountability.ports import IWriteActRepository
from winter_fleet.hub.domain.chunk.model import Chunk, ChunkFacts, RouteReleaseCause, holds_claim
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.route import IWriteChunkRouteRepository
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions
from winter_fleet.hub.domain.runners.lifecycle_version import RunnerLifecycleVersion
from winter_fleet.hub.domain.runners.route import Route

#: The statuses detach may release a live route from: every non-terminal one, ``delivering`` included.
DETACHABLE: frozenset[ChunkStatus] = frozenset(ChunkStatus) - TERMINAL_STATUSES


class NotRouted(Exception):
    """A detach targeted a chunk with no live route, or one whose route holds no claim — there is
    nothing to release."""


def holds(status: ChunkStatus | None) -> bool:
    """Whether a live route on a chunk at ``status`` is still a holding: a terminal chunk's leftover
    route is none. A chunk with no status facts counts as held."""
    return status is None or holds_claim(status)


def held_routes(routes: Sequence[Route], statuses: Mapping[str, ChunkStatus]) -> list[Route]:
    """The routes among ``routes`` that still hold their chunk — retirement's holdings."""
    return [route for route in routes if holds(statuses.get(route.chunk_id))]


def refuse_detach(chunk_id: str, route: Route | None, status: ChunkStatus | None) -> None:
    """Raise :class:`NotRouted` unless the operator may release ``route`` from a chunk at
    ``status`` (:data:`DETACHABLE`)."""
    if route is None:
        raise NotRouted(f"chunk {chunk_id} has no live route")
    if status is not None and status not in DETACHABLE:
        raise NotRouted(f"chunk {chunk_id} is {status}: its route holds no claim")


def releasable_by(route: Route | None, status: ChunkStatus | None, *, runner_id: str) -> bool:
    """Whether retirement's release pass may release ``route`` for ``runner_id``: only while that
    runner still holds it and the chunk still holds a claim."""
    return route is not None and route.runner_id == runner_id and holds(status)


class DetachService:
    """Release a chunk from its runner without touching any escalation — ``winter hub chunk detach``."""

    def __init__(
        self,
        *,
        route: IWriteChunkRouteRepository,
        facts: IReadChunkFactsRepository,
        acts: IWriteActRepository,
        transactions: IHubTransactions,
        clock: IClock,
    ) -> None:
        self._route = route
        self._facts = facts
        self._acts = acts
        self._transactions = transactions
        self._clock = clock

    def detach(self, chunk: Chunk, *, by: Actor) -> int:
        """Release the chunk's live route so it re-derives ``ready``.

        Raises :class:`NotRouted` if the chunk has no live route, or its route is left on a
        terminal chunk — there is nothing to release. Returns the freshly-written
        ``route_released.id``."""
        with self._transactions.begin() as unit:
            transaction = unit.lock_chunks([chunk.chunk_id])
            route = self._route.route_of(chunk.chunk_id, transaction=transaction)
            status = (
                _status(self._facts.load_facts(chunk.chunk_id, transaction=transaction)) if route is not None else None
            )
            refuse_detach(chunk.chunk_id, route, status)
            at = self._clock.now()
            released_id = self._route.record_route_released(
                chunk.chunk_id, at=at, cause=RouteReleaseCause.DETACH, transaction=transaction
            )
            self._acts.record(chunk_act(by, "detach", chunk.chunk_id, chunk.project_id, at=at), transaction=transaction)
            return released_id

    def release_held(self, chunk: Chunk, *, runner: RunnerLifecycleVersion) -> int | None:
        """:meth:`detach`, only while ``runner`` still holds the chunk — retirement's release
        pass, for the retirement ``runner``'s lifecycle version stands at. ``None`` when the route
        is gone, another runner's by now, or left on a terminal chunk, which holds no claim to
        release. A runner whose lifecycle has moved past that version since raises
        :class:`~winter_fleet.hub.domain.runners.registration.RunnerLifecycleConflict`, releasing
        nothing: a route it holds may be one it claimed after it was reinstated. It records no act: it is the
        retirement's own effect, which nobody asked for a chunk at a time."""
        with self._transactions.begin() as unit:
            transaction = unit.lock_chunks([chunk.chunk_id])
            route = self._route.route_of(chunk.chunk_id, transaction=transaction)
            status = (
                _status(self._facts.load_facts(chunk.chunk_id, transaction=transaction)) if route is not None else None
            )
            if not releasable_by(route, status, runner_id=runner.runner_id):
                return None
            return self._route.record_route_released(
                chunk.chunk_id,
                at=self._clock.now(),
                cause=RouteReleaseCause.RETIREMENT,
                expected_runner=runner,
                transaction=transaction,
            )


def _status(facts: ChunkFacts | None) -> ChunkStatus | None:
    return None if facts is None else facts.status()
