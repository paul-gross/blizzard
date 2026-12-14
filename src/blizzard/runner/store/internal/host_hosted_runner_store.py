"""SQLAlchemy adapter for the hosted-runner repository seam (package-private).

Host-scoped: ``hosted_runners`` and ``hosted_runner_facts`` say which runners are the host's, so every statement here
names its runner explicitly and none names a runner-scoped table. Every write joins the caller's unit, which covers
``hosting_lock()``; an ingest's copy hosts its runner through ``host_carried_locked``, on the copy's transaction."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy import Connection, Row, and_, exists, func, inspect, select

from blizzard.foundation.logging import get_logger
from blizzard.foundation.store.batching import id_batches
from blizzard.runner.hosting.model import (
    SEED,
    HostedRoster,
    HostedRunner,
    HostedRunnerFact,
    HostedRunnerOp,
    HostingFact,
)
from blizzard.runner.hosting.ports import IWriteHostedRunnerRepository
from blizzard.runner.store.internal.row_transfer import handle_of, removal_of
from blizzard.runner.store.internal.transactions import connection_for, connection_in
from blizzard.runner.store.schema import hosted_runner_facts, hosted_runners
from blizzard.runner.store.scoped import RunnerStoreConnections
from blizzard.runner.transactions import LockedRunnerTransaction, RunnerReadTransaction, hosting_lock
from blizzard.runner.transfer.rows import IRunnerRemovalHandle, IRunnerTransferHandle, IWriteCarriedHosting

_log = get_logger("blizzard.runner.store")


class HostHostedRunnerStore:
    """Read-write adapter over the host's hosted runners and their facts."""

    def __init__(self, store: RunnerStoreConnections) -> None:
        self._store = store

    def hosted_runner_ids(self) -> frozenset[str]:
        with self._store.connect() as conn:
            return frozenset(str(runner_id) for runner_id in conn.execute(select(hosted_runners.c.runner_id)).scalars())

    def roster(self) -> HostedRoster:
        with self._store.connect() as conn:
            return _roster(conn)

    def active(self) -> tuple[str, ...]:
        return self.roster().active

    def retired(self, *, transaction: RunnerReadTransaction | None = None) -> frozenset[str]:
        with connection_in(self._store, transaction, "retired") as conn:
            return _roster(conn).retired

    def facts(self, runner_id: str) -> tuple[HostedRunnerFact, ...]:
        with self._store.connect() as conn:
            rows = conn.execute(
                select(hosted_runner_facts)
                .where(hosted_runner_facts.c.runner_id == runner_id)
                .order_by(hosted_runner_facts.c.id)
            )
            return tuple(_fact(row) for row in rows)

    def all_hosted(self) -> tuple[HostedRunner, ...]:
        with self._store.read_transaction() as conn:
            order = {
                str(row.runner_id): position
                for position, row in enumerate(
                    conn.execute(
                        select(hosted_runners.c.runner_id).order_by(
                            hosted_runners.c.added_at, hosted_runners.c.runner_id
                        )
                    )
                )
            }
            facts: dict[str, list[HostedRunnerFact]] = {}
            for row in conn.execute(select(hosted_runner_facts).order_by(hosted_runner_facts.c.id)):
                facts.setdefault(str(row.runner_id), []).append(_fact(row))
        return tuple(
            HostedRunner(runner_id=runner_id, facts=tuple(held))
            for runner_id, held in sorted(facts.items(), key=lambda item: order.get(item[0], len(order)))
            if runner_id in order
        )

    def host(
        self,
        runner_ids: Sequence[str],
        hosting: HostingFact,
        *,
        alongside: Sequence[str],
        transaction: LockedRunnerTransaction,
    ) -> tuple[str, ...]:
        conn = connection_for(self._store, transaction, key=hosting_lock())
        if alongside and not _hosts_any(conn):
            _host_all(conn, alongside, HostingFact(actor=SEED, door=SEED, at=hosting.at))
        hosted = _host_all(conn, runner_ids, hosting)
        if hosted:
            _log.info("runners hosted", runner_ids=list(hosted), door=hosting.door, actor=hosting.actor)
        return hosted

    def host_carried_locked(
        self, handle: IRunnerTransferHandle, hosting: HostingFact, *, alongside: Sequence[str]
    ) -> bool:
        copy = handle_of(handle)
        hosted = _host_beside(copy.destination, copy.runner_id, hosting, alongside)
        _log.info("carried runner hosted", runner_id=copy.runner_id, hosted=hosted)
        return hosted

    def record_retired(self, runner_id: str, hosting: HostingFact, *, transaction: LockedRunnerTransaction) -> bool:
        conn = connection_for(self._store, transaction, key=hosting_lock())
        if _retired(conn, runner_id):
            return False
        _host(conn, runner_id, hosting)
        _append_fact(conn, runner_id, HostedRunnerOp.RETIRED, hosting)
        _log.info("hosted runner retired", runner_id=runner_id, door=hosting.door, actor=hosting.actor)
        return True

    def append_fact(
        self, runner_id: str, op: HostedRunnerOp, hosting: HostingFact, *, transaction: LockedRunnerTransaction
    ) -> None:
        _append_fact(connection_for(self._store, transaction, key=hosting_lock()), runner_id, op, hosting)
        _log.info("hosted runner fact recorded", runner_id=runner_id, op=str(op), door=hosting.door)

    def drop_removed_locked(self, handle: IRunnerRemovalHandle) -> bool:
        removal = removal_of(handle)
        conn = removal.conn
        dropped = False
        if hosted_runners.name in inspect(conn).get_table_names():
            conn.execute(hosted_runner_facts.delete().where(hosted_runner_facts.c.runner_id == removal.runner_id))
            dropped = bool(
                conn.execute(hosted_runners.delete().where(hosted_runners.c.runner_id == removal.runner_id)).rowcount
            )
        _log.info("removed hosted runner dropped", runner_id=removal.runner_id, dropped=dropped)
        return dropped


def _roster(conn: Connection) -> HostedRoster:
    """Every hosted runner holding a fact, in the order it was first hosted, split by whether any fact retires it —
    one read, so the two sets come from one snapshot."""
    holds_fact = exists().where(hosted_runner_facts.c.runner_id == hosted_runners.c.runner_id)
    rows = conn.execute(
        select(hosted_runners.c.runner_id, _retires(hosted_runners.c.runner_id).label("retired"))
        .where(holds_fact)
        .order_by(hosted_runners.c.added_at, hosted_runners.c.runner_id)
    ).all()
    return HostedRoster(
        active=tuple(str(row.runner_id) for row in rows if not row.retired),
        retired=frozenset(str(row.runner_id) for row in rows if row.retired),
    )


def _retires(runner_id: Any) -> Any:
    """Whether a ``retired`` fact names ``runner_id`` — retirement is final, so one is enough."""
    return exists().where(
        and_(hosted_runner_facts.c.runner_id == runner_id, hosted_runner_facts.c.op == str(HostedRunnerOp.RETIRED))
    )


def _retired(conn: Connection, runner_id: str) -> bool:
    return bool(conn.execute(select(_retires(runner_id))).scalar_one())


def _host_beside(conn: Connection, runner_id: str, hosting: HostingFact, alongside: Sequence[str]) -> bool:
    """Host ``runner_id`` on ``conn``'s open transaction; a store hosting no runner yet first hosts every runner
    ``alongside`` under the seed's door and actor. Whether ``runner_id`` was hosted."""
    if alongside and not _hosts_any(conn):
        _host_all(conn, alongside, HostingFact(actor=SEED, door=SEED, at=hosting.at))
    return bool(_host_all(conn, [runner_id], hosting))


def _hosts_any(conn: Connection) -> bool:
    """Whether the store holds any hosted row, read on ``conn``'s open transaction."""
    return bool(conn.execute(select(func.count()).select_from(hosted_runners)).scalar_one())


def _host_all(conn: Connection, runner_ids: Sequence[str], hosting: HostingFact) -> tuple[str, ...]:
    """Host each of ``runner_ids`` the store does not already hold — added or retired, so a retired runner is never
    brought back — on ``conn``'s open transaction, reading the held ones in one batched read. The ones hosted, in
    order."""
    held: set[str] = set()
    for batch in id_batches(list(dict.fromkeys(runner_ids))):
        held.update(
            str(runner_id)
            for runner_id in conn.execute(
                select(hosted_runners.c.runner_id).where(hosted_runners.c.runner_id.in_(batch))
            ).scalars()
        )
    hosted: list[str] = []
    for runner_id in runner_ids:
        if runner_id in held:
            continue
        _insert_hosted(conn, runner_id, hosting)
        held.add(runner_id)
        hosted.append(runner_id)
    return tuple(hosted)


def _host(conn: Connection, runner_id: str, hosting: HostingFact) -> bool:
    """Give ``runner_id`` a hosted row and an ``added`` fact on ``conn``'s open transaction, unless the store already
    holds it — added or retired, so a retired runner is never brought back. Whether it was hosted."""
    held = conn.execute(select(hosted_runners.c.runner_id).where(hosted_runners.c.runner_id == runner_id)).first()
    if held is not None:
        return False
    _insert_hosted(conn, runner_id, hosting)
    return True


def _insert_hosted(conn: Connection, runner_id: str, hosting: HostingFact) -> None:
    conn.execute(hosted_runners.insert().values(runner_id=runner_id, added_at=hosting.at, added_by=hosting.actor))
    _append_fact(conn, runner_id, HostedRunnerOp.ADDED, hosting)


def _append_fact(conn: Connection, runner_id: str, op: HostedRunnerOp, hosting: HostingFact) -> None:
    conn.execute(
        hosted_runner_facts.insert().values(
            runner_id=runner_id, recorded_at=hosting.at, op=str(op), actor=hosting.actor, door=hosting.door
        )
    )


def _fact(row: Row[Any]) -> HostedRunnerFact:
    return HostedRunnerFact(
        runner_id=str(row.runner_id),
        recorded_at=row.recorded_at,
        op=HostedRunnerOp(row.op),
        actor=str(row.actor),
        door=row.door,
    )


_host_hosted_runner_store_conforms: type[IWriteHostedRunnerRepository] = HostHostedRunnerStore
_carried_hosting_conforms: type[IWriteCarriedHosting] = HostHostedRunnerStore
