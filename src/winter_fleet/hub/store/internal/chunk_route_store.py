"""SQLAlchemy adapter for the chunk route seam (package-private).

All ``sqlalchemy`` usage is confined here (``bzh:dependency-inversion``). Facts only
(``bzh:facts-not-status``): every write appends a row; nothing here derives status.
Timestamps arrive already stamped (``bzh:injected-clock``)."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime

from sqlalchemy import Connection

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.ids import Id
from winter_fleet.foundation.store.batching import id_batches
from winter_fleet.hub.domain.chunk.model import RouteReleaseCause
from winter_fleet.hub.domain.chunk.ports.fence import Claimant, EpochOwner, FenceRefusal
from winter_fleet.hub.domain.chunk.ports.route import IWriteChunkRouteRepository
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction, ReadTransaction, Transaction
from winter_fleet.hub.domain.runners.lifecycle_version import RunnerLifecycleVersion
from winter_fleet.hub.domain.runners.route import Route
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal.chunk_rows import (
    latest_epoch,
    mint_admission,
    next_route_seq,
    record_epoch_owner,
    route_of_conn,
    routes_of_conn,
)
from winter_fleet.hub.store.internal.high_water import advance_high_water
from winter_fleet.hub.store.internal.lifecycle_versions import require_runner_lifecycles
from winter_fleet.hub.store.internal.step_start_rows import end_visit, start_visit
from winter_fleet.hub.store.scoped import ScopedConnections
from winter_fleet.hub.store.transactions import (
    connection_for,
    connection_in,
)

_ROUTE_PREFIX = "route"


class ChunkRouteStore:
    """The chunk's claim/route lifecycle — created, released, re-keyed."""

    def __init__(self, store: ScopedConnections, clock: IClock) -> None:
        self._store = store
        self._clock = clock

    def route_of(self, chunk_id: str, *, transaction: ReadTransaction | None = None) -> Route | None:
        """The chunk's live route, or ``None`` if its newest release has caught up to it."""
        with connection_in(self._store, transaction, "route_of") as conn:
            return route_of_conn(conn, chunk_id)

    def load_all_routes(self) -> dict[str, Route]:
        """See :meth:`~winter_fleet.hub.domain.chunk.ports.route.IReadChunkRouteRepository.load_all_routes` —
        one bounded query per route table, each chunk's newest fact picked in SQL, deferring liveness
        to the same :class:`~winter_fleet.hub.domain.chunk.model.RouteHistory.newest` tie-break
        :func:`route_of_conn` uses. Shared with :meth:`routes_for` via :meth:`_routes`."""
        with self._store.read("load_all_routes") as conn:
            return self._routes(conn, None)

    def routes_for(self, chunk_ids: Iterable[str]) -> dict[str, Route]:
        """See :meth:`~winter_fleet.hub.domain.chunk.ports.route.IReadChunkRouteRepository.routes_for` —
        :meth:`load_all_routes`'s own shape, scoped to ``ids`` via
        :meth:`_routes`'s ``chunk_id.in_(ids)`` filters rather than a fleet-wide read."""
        ids = list(chunk_ids)
        if not ids:
            return {}
        with self._store.read("routes_for") as conn:
            return self._routes(conn, ids)

    def live_routes_of_runner(self, runner_id: str) -> list[Route]:
        """See :meth:`~winter_fleet.hub.domain.chunk.ports.route.IReadChunkRouteRepository.live_routes_of_runner` —
        the chunks this runner ever routed, resolved through :meth:`_routes`, kept where the
        live route is still this runner's."""
        with self._store.read("live_routes_of_runner") as conn:
            chunk_ids = [
                row.chunk_id
                for row in conn.execute(
                    self._store.select(s.route_created, s.route_created.c.chunk_id)
                    .where(s.route_created.c.runner_id == runner_id)
                    .distinct()
                ).all()
            ]
            if not chunk_ids:
                return []
            routes = self._routes(conn, chunk_ids)
        return sorted((r for r in routes.values() if r.runner_id == runner_id), key=lambda r: r.chunk_id)

    def live_routes_of_runners(self, runner_ids: Iterable[str]) -> dict[str, list[Route]]:
        """See :meth:`~winter_fleet.hub.domain.chunk.ports.route.IReadChunkRouteRepository.live_routes_of_runners` —
        :meth:`live_routes_of_runner`'s shape over a set: one candidate read per runner batch, then one
        :meth:`_routes` pass over the union, each route kept only under the asked runner that still holds it."""
        asked = set(runner_ids)
        if not asked:
            return {}
        with self._store.read("live_routes_of_runners") as conn:
            candidates: set[str] = set()
            for batch in id_batches(sorted(asked)):
                candidates.update(
                    row.chunk_id
                    for row in conn.execute(
                        self._store.select(s.route_created, s.route_created.c.chunk_id)
                        .where(s.route_created.c.runner_id.in_(batch))
                        .distinct()
                    ).all()
                )
            if not candidates:
                return {}
            routes = self._routes(conn, sorted(candidates))
        held: dict[str, list[Route]] = {}
        for route in sorted(routes.values(), key=lambda r: r.chunk_id):
            if route.runner_id in asked:
                held.setdefault(route.runner_id, []).append(route)
        return held

    def _routes(self, conn: Connection, chunk_ids: list[str] | None) -> dict[str, Route]:
        """:meth:`load_all_routes`/:meth:`routes_for`'s shared entry — ``chunk_ids=None``
        reads fleet-wide in one pass; otherwise batches through :func:`id_batches`
        (`bzh:bulk-reconstitution`)."""
        if chunk_ids is None:
            return self._routes_batch(conn, None)
        result: dict[str, Route] = {}
        for batch in id_batches(chunk_ids):
            result.update(self._routes_batch(conn, batch))
        return result

    def _routes_batch(self, conn: Connection, chunk_ids: Sequence[str] | None) -> dict[str, Route]:
        """One batch (or the whole fleet, when ``chunk_ids`` is ``None``) — :func:`routes_of_conn`,
        shared by both of :meth:`_routes`'s branches and by :func:`route_of_conn`."""
        return routes_of_conn(conn, chunk_ids)

    def runner_high_water(self, runner_id: str) -> int:
        with self._store.read("runner_high_water") as conn:
            row = conn.execute(
                self._store.select(s.runner_high_water, s.runner_high_water.c.seq).where(
                    s.runner_high_water.c.runner_id == runner_id
                )
            ).one_or_none()
            return int(row.seq) if row is not None else 0

    def record_route(
        self,
        route: Route,
        *,
        token_hash: str,
        at: datetime,
        transaction: LockedTransaction,
        step_node_id: str | None = None,
    ) -> str:
        conn = connection_for(self._store, transaction, chunk=route.chunk_id)
        route_id = Id.mint(_ROUTE_PREFIX, self._clock).value
        conn.execute(
            self._store.insert(s.route_created).values(
                route_id=route_id,
                chunk_id=route.chunk_id,
                runner_id=route.runner_id,
                workspace_id=route.workspace_id,
                shell_checks=route.shell_checks,
                created_at=at,
                seq=next_route_seq(conn, route.chunk_id),
            )
        )
        for env_id in route.environment_ids:
            conn.execute(self._store.insert(s.route_environments).values(route_id=route_id, environment_id=env_id))
        conn.execute(
            self._store.insert(s.route_token_minted).values(
                chunk_id=route.chunk_id,
                token_hash=token_hash,
                seq=next_route_seq(conn, route.chunk_id),
                minted_at=at,
            )
        )
        reserved = latest_epoch(conn, route.chunk_id) + 1
        record_epoch_owner(conn, route.chunk_id, reserved, EpochOwner.runner(route.runner_id), at=at)
        if step_node_id is not None:
            start_visit(
                conn, route.chunk_id, node_id=step_node_id, entered_by=f"claim:{route_id}", at=at, clock=self._clock
            )
        return route_id

    def record_route_released(
        self,
        chunk_id: str,
        *,
        at: datetime,
        cause: RouteReleaseCause,
        reason: str | None = None,
        expected_runner: RunnerLifecycleVersion | None = None,
        transaction: LockedTransaction,
    ) -> int:
        conn = connection_for(self._store, transaction, chunk=chunk_id)
        if expected_runner is not None:
            require_runner_lifecycles(conn, {expected_runner.runner_id: expected_runner.version})
        end_visit(conn, chunk_id, at=at)
        result = conn.execute(
            self._store.insert(s.route_released).values(
                chunk_id=chunk_id,
                released_at=at,
                seq=next_route_seq(conn, chunk_id),
                cause=cause.value,
                reason=reason,
            )
        )
        key = result.inserted_primary_key
        return int(key[0]) if key is not None else 0

    def record_route_token(
        self, chunk_id: str, *, token_hash: str, at: datetime, transaction: LockedTransaction
    ) -> None:
        """Same allocator as :meth:`record_route`'s own token fact, its own call rather than a fixed +1, so it stays
        correctly ordered against a concurrent create/release/re-key on this chunk."""
        conn = connection_for(self._store, transaction, chunk=chunk_id)
        conn.execute(
            self._store.insert(s.route_token_minted).values(
                chunk_id=chunk_id,
                token_hash=token_hash,
                seq=next_route_seq(conn, chunk_id),
                minted_at=at,
            )
        )

    def record_lease_minted(
        self, chunk_id: str, *, epoch: int, claimant: Claimant, at: datetime, transaction: LockedTransaction
    ) -> FenceRefusal | None:
        conn = connection_for(self._store, transaction, chunk=chunk_id)
        admission = mint_admission(conn, chunk_id, epoch=epoch, runner_id=claimant.runner_id)
        refusal = admission.refusal(claimant)
        if refusal is not None:
            return refusal
        if admission.takes_ownership():
            record_epoch_owner(conn, chunk_id, epoch, EpochOwner.runner(claimant.runner_id), at=at)
        conn.execute(
            self._store.insert(s.lease_facts).values(
                chunk_id=chunk_id,
                epoch=epoch,
                runner_id=claimant.runner_id,
                minted_at=at,
                lease_id=claimant.lease_id,
            )
        )
        return None

    def set_runner_high_water(
        self, runner_id: str, *, seq: int, expected: int, at: datetime, transaction: Transaction
    ) -> None:
        advance_high_water(
            connection_for(self._store, transaction),
            s.runner_high_water,
            s.runner_high_water.c.runner_id,
            runner_id,
            seq=seq,
            expected=expected,
            at=at,
        )


_route_conforms: type[IWriteChunkRouteRepository] = ChunkRouteStore
