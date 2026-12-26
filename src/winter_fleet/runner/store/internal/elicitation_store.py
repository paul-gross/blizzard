"""SQLAlchemy adapter for the in-flight-elicitation repository seam (package-private)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import and_

from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.store.batching import id_batches
from winter_fleet.runner.leases.elicitation import (
    ElicitationNotRecorded,
    ElicitationVerb,
    IWriteElicitationRepository,
    PendingElicitation,
)
from winter_fleet.runner.store.internal.transactions import read_in
from winter_fleet.runner.store.schema import in_flight_elicitations
from winter_fleet.runner.store.scoped import RunnerStoreConnections
from winter_fleet.runner.transactions import RunnerReadTransaction

#: The area whose tables this module writes, matched against each table's ``info["owner"]``.
AREA = "elicitations"

_log = get_logger("winter_fleet.runner.store")


class ElicitationStore:
    """Read-write in-flight-elicitation adapter over the runner store engine."""

    def __init__(self, store: RunnerStoreConnections) -> None:
        self._store = store

    def in_flight_elicitation(self, lease_id: str, epoch: int) -> PendingElicitation | None:
        row = self._store.all(
            self._store.select(in_flight_elicitations).where(
                and_(in_flight_elicitations.c.lease_id == lease_id, in_flight_elicitations.c.epoch == epoch)
            )
        )
        if not row:
            return None
        r = row[0]
        return PendingElicitation(
            id=int(r.id),
            lease_id=str(r.lease_id),
            epoch=int(r.epoch),
            pid=int(r.pid) if r.pid is not None else None,
            process_start_time=str(r.process_start_time) if r.process_start_time is not None else None,
            pgid=int(r.pgid) if r.pgid is not None else None,
            output_path=str(r.output_path),
            first_launched_at=r.first_launched_at,
            relaunch_count=int(r.relaunch_count),
        )

    def in_flight_elicitations(
        self, pairs: Sequence[tuple[str, int]], *, transaction: RunnerReadTransaction | None = None
    ) -> dict[tuple[str, int], PendingElicitation]:
        if not pairs:
            return {}
        wanted = set(pairs)
        lease_ids = sorted({lease_id for lease_id, _ in pairs})
        result: dict[tuple[str, int], PendingElicitation] = {}
        with read_in(self._store, transaction, "in_flight_elicitations") as conn:
            rows = [
                row
                for batch in id_batches(lease_ids)
                for row in conn.execute(
                    self._store.select(in_flight_elicitations).where(in_flight_elicitations.c.lease_id.in_(batch))
                )
            ]
        for r in rows:
            key = (str(r.lease_id), int(r.epoch))
            if key not in wanted:
                continue
            result[key] = PendingElicitation(
                id=int(r.id),
                lease_id=key[0],
                epoch=key[1],
                pid=int(r.pid) if r.pid is not None else None,
                process_start_time=str(r.process_start_time) if r.process_start_time is not None else None,
                pgid=int(r.pgid) if r.pgid is not None else None,
                output_path=str(r.output_path),
                first_launched_at=r.first_launched_at,
                relaunch_count=int(r.relaunch_count),
            )
        return result

    def in_flight_elicitation_lease_ids(self) -> set[str]:
        rows = self._store.all(self._store.select(in_flight_elicitations, in_flight_elicitations.c.lease_id))
        return {str(r.lease_id) for r in rows}

    def in_flight_elicitations_by_lease(self) -> dict[str, PendingElicitation]:
        rows = self._store.all(self._store.select(in_flight_elicitations))
        return {
            str(r.lease_id): PendingElicitation(
                id=int(r.id),
                lease_id=str(r.lease_id),
                epoch=int(r.epoch),
                pid=int(r.pid) if r.pid is not None else None,
                process_start_time=str(r.process_start_time) if r.process_start_time is not None else None,
                pgid=int(r.pgid) if r.pgid is not None else None,
                output_path=str(r.output_path),
                first_launched_at=r.first_launched_at,
                relaunch_count=int(r.relaunch_count),
            )
            for r in rows
        }

    def record_elicitation_launch(self, lease_id: str, epoch: int, *, output_path: str, at: datetime) -> None:
        # Delete-then-insert: a fresh launch for this (lease, epoch) always starts a clean
        # record — the prior epoch's row, if any, was already cleared on its own collect.
        with self._store.begin() as conn:
            conn.execute(
                self._store.delete(in_flight_elicitations).where(
                    and_(in_flight_elicitations.c.lease_id == lease_id, in_flight_elicitations.c.epoch == epoch)
                )
            )
            conn.execute(
                self._store.insert(in_flight_elicitations).values(
                    lease_id=lease_id,
                    epoch=epoch,
                    pid=None,
                    process_start_time=None,
                    pgid=None,
                    output_path=output_path,
                    first_launched_at=at,
                    relaunch_count=0,
                )
            )
        _log.info("elicitation launch recorded", lease_id=lease_id, epoch=epoch, output_path=output_path)

    def record_elicitation_started(
        self, lease_id: str, epoch: int, *, pid: int, process_start_time: str, pgid: int | None = None
    ) -> None:
        with self._store.begin() as conn:
            result = conn.execute(
                self._store.update(in_flight_elicitations)
                .where(and_(in_flight_elicitations.c.lease_id == lease_id, in_flight_elicitations.c.epoch == epoch))
                .values(pid=pid, process_start_time=process_start_time, pgid=pgid)
            )
            if result.rowcount == 0:
                raise ElicitationNotRecorded(ElicitationVerb.STARTED, lease_id, epoch)
        _log.info("elicitation started", lease_id=lease_id, epoch=epoch, pid=pid, pgid=pgid)

    def record_elicitation_relaunch(self, lease_id: str, epoch: int, *, output_path: str) -> None:
        with self._store.begin() as conn:
            existing = conn.execute(
                self._store.select(in_flight_elicitations, in_flight_elicitations.c.relaunch_count).where(
                    and_(in_flight_elicitations.c.lease_id == lease_id, in_flight_elicitations.c.epoch == epoch)
                )
            ).one_or_none()
            if existing is None:
                raise ElicitationNotRecorded(ElicitationVerb.RELAUNCH, lease_id, epoch)
            conn.execute(
                self._store.update(in_flight_elicitations)
                .where(and_(in_flight_elicitations.c.lease_id == lease_id, in_flight_elicitations.c.epoch == epoch))
                .values(
                    pid=None,
                    process_start_time=None,
                    pgid=None,
                    output_path=output_path,
                    relaunch_count=int(existing.relaunch_count) + 1,
                )
            )
        _log.info("elicitation relaunch recorded", lease_id=lease_id, epoch=epoch, output_path=output_path)

    def clear_elicitation(self, lease_id: str, epoch: int) -> None:
        with self._store.begin() as conn:
            conn.execute(
                self._store.delete(in_flight_elicitations).where(
                    and_(in_flight_elicitations.c.lease_id == lease_id, in_flight_elicitations.c.epoch == epoch)
                )
            )
        _log.info("elicitation cleared", lease_id=lease_id, epoch=epoch)


_elicitation_store_conforms: type[IWriteElicitationRepository] = ElicitationStore
