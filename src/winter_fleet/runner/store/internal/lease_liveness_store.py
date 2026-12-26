"""SQLAlchemy adapter for the lease-liveness repository seam (package-private).

Heartbeat and spawn facts. A spawn's transcript segment and park resume are the domain's to compose with the spawn
write in one unit; this adapter writes neither."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta

from sqlalchemy import ColumnElement, Connection, FromClause, and_, func, or_

from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.store.batching import id_batches
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.harness.observation import ExecutionLiveness
from winter_fleet.runner.leases.liveness import (
    ExecutionEvidence,
    IWriteLeaseLivenessRepository,
    LeaseLivenessFacts,
    SpawnSettings,
)
from winter_fleet.runner.store.internal.transactions import lease_write_in, read_in
from winter_fleet.runner.store.schema import (
    execution_observations,
    heartbeats,
    lease_spawns,
    leases,
)
from winter_fleet.runner.store.scoped import RunnerStoreConnections
from winter_fleet.runner.transactions import RunnerReadTransaction, RunnerTransaction

#: The area whose tables this module writes, matched against each table's ``info["owner"]``.
AREA = "leases"

_log = get_logger("winter_fleet.runner.store")


def _lease_generation(store: RunnerStoreConnections, conn: Connection, lease_id: str) -> int:
    """This lease's spawn generation as of the row just written in THIS transaction —
    shared by :meth:`~LeaseLivenessStore.record_spawn`'s single-shot write and
    :meth:`~LeaseLivenessStore.record_identified_spawn`'s phase-two write, since either one
    inserts (or, for the two-phase path, already inserted at phase one) exactly one
    ``lease_spawns`` row per generation regardless of whether it identifies successfully."""
    return int(
        conn.execute(store.select(lease_spawns, func.count()).where(lease_spawns.c.lease_id == lease_id)).scalar_one()
    )


def _open_provisional_spawn_id(
    store: RunnerStoreConnections, conn: Connection, lease_id: str, *, required: bool = True
) -> int | None:
    """The newest ``lease_spawns`` row for ``lease_id`` with no ``session_id`` yet —
    phase one's own row, found by :meth:`~LeaseLivenessStore.record_identified_spawn` and
    :meth:`~LeaseLivenessStore.record_identity_failed` to close it one way or the other.
    ``session_id IS NULL`` alone can't tell that apart from a pre-two-phase legacy row (an
    additive migration, no backfill) — requiring ``pid`` non-NULL too is what does."""
    row = conn.execute(
        store.select(lease_spawns, lease_spawns.c.id)
        .where(
            lease_spawns.c.lease_id == lease_id,
            lease_spawns.c.session_id.is_(None),
            lease_spawns.c.pid.isnot(None),
        )
        # `id` breaks no tie here — it IS the ordering fact (`bzh:sql-portable`): insertion
        # order, not a timestamp, is what "newest provisional generation" means.
        .order_by(lease_spawns.c.id.desc())
        .limit(1)
    ).one_or_none()
    if row is None:
        if required:
            raise ValueError(f"lease {lease_id} has no open provisional spawn generation to identify")
        return None
    return int(row.id)


_LATER_EVIDENCE = execution_observations.alias("later_evidence")


def _qualifying_evidence(observed: FromClause) -> tuple[ColumnElement[bool], ...]:
    """An observation's evidence counts when it saw the worker alive, at an instant no later than its own
    sample: evidence produced after its own sample was taken is no evidence at all."""
    return (
        observed.c.liveness == ExecutionLiveness.ALIVE.value,
        observed.c.evidence_at.isnot(None),
        observed.c.evidence_at <= observed.c.observed_at,
    )


class LeaseLivenessStore:
    """Read-write liveness adapter over the runner store engine."""

    def __init__(self, store: RunnerStoreConnections) -> None:
        self._store = store

    # --- reads --------------------------------------------------------------

    def latest_heartbeat(self, lease_id: str) -> datetime | None:
        stmt = self._store.select(heartbeats, func.max(heartbeats.c.beat_at)).where(heartbeats.c.lease_id == lease_id)
        with self._store.connect() as conn:
            value = conn.execute(stmt).scalar_one_or_none()
        return value

    def latest_spawn(self, lease_id: str) -> datetime | None:
        stmt = self._store.select(lease_spawns, func.max(lease_spawns.c.spawned_at)).where(
            lease_spawns.c.lease_id == lease_id
        )
        with self._store.connect() as conn:
            value = conn.execute(stmt).scalar_one_or_none()
        return value

    def liveness_facts(
        self, lease_ids: Sequence[str], *, transaction: RunnerReadTransaction | None = None
    ) -> dict[str, LeaseLivenessFacts]:
        if not lease_ids:
            return {}
        heartbeat_by_lease: dict[str, datetime] = {}
        spawn_by_lease: dict[str, tuple[datetime, int]] = {}
        evidence_by_lease: dict[str, ExecutionEvidence] = {}
        with read_in(self._store, transaction, "liveness_facts") as conn:
            for batch in id_batches(lease_ids):
                hb_stmt = (
                    self._store.select(
                        heartbeats, heartbeats.c.lease_id, func.max(heartbeats.c.beat_at).label("beat_at")
                    )
                    .where(heartbeats.c.lease_id.in_(batch))
                    .group_by(heartbeats.c.lease_id)
                )
                for row in conn.execute(hb_stmt):
                    heartbeat_by_lease[str(row.lease_id)] = row.beat_at
                sp_stmt = (
                    self._store.select(
                        lease_spawns,
                        lease_spawns.c.lease_id,
                        func.max(lease_spawns.c.spawned_at).label("spawned_at"),
                        func.count().label("generation"),
                    )
                    .where(lease_spawns.c.lease_id.in_(batch))
                    .group_by(lease_spawns.c.lease_id)
                )
                for row in conn.execute(sp_stmt):
                    spawn_by_lease[str(row.lease_id)] = (row.spawned_at, int(row.generation))
                observed = execution_observations
                ev_stmt = (
                    self._store.select(
                        observed,
                        observed.c.lease_id,
                        observed.c.generation,
                        func.max(observed.c.evidence_at).label("evidence_at"),
                    )
                    .where(
                        observed.c.lease_id.in_(batch),
                        *_qualifying_evidence(observed),
                        # Only the newest generation holding qualifying evidence answers for its lease.
                        ~self._store.exists(
                            _LATER_EVIDENCE,
                            _LATER_EVIDENCE.c.lease_id == observed.c.lease_id,
                            _LATER_EVIDENCE.c.generation > observed.c.generation,
                            *_qualifying_evidence(_LATER_EVIDENCE),
                        ),
                    )
                    .group_by(observed.c.lease_id, observed.c.generation)
                )
                for row in conn.execute(ev_stmt):
                    evidence_by_lease[str(row.lease_id)] = ExecutionEvidence(
                        generation=int(row.generation), evidence_at=row.evidence_at
                    )
        facts: dict[str, LeaseLivenessFacts] = {}
        for lease_id in set(heartbeat_by_lease) | set(spawn_by_lease):
            spawn = spawn_by_lease.get(lease_id)
            facts[lease_id] = LeaseLivenessFacts(
                latest_heartbeat=heartbeat_by_lease.get(lease_id),
                latest_spawn=spawn[0] if spawn is not None else None,
                generation=spawn[1] if spawn is not None else 0,
                latest_evidence=evidence_by_lease.get(lease_id),
            )
        return facts

    def lease_generations(
        self, lease_ids: Sequence[str], *, transaction: RunnerReadTransaction | None = None
    ) -> dict[str, int]:
        if not lease_ids:
            return {}
        result: dict[str, int] = {}
        with read_in(self._store, transaction, "lease_generations") as conn:
            for batch in id_batches(lease_ids):
                stmt = (
                    self._store.select(lease_spawns, lease_spawns.c.lease_id, func.count().label("n"))
                    .where(lease_spawns.c.lease_id.in_(batch))
                    .group_by(lease_spawns.c.lease_id)
                )
                for row in conn.execute(stmt):
                    result[str(row.lease_id)] = int(row.n)
        return result

    def lease_generation(self, lease_id: str) -> int:
        stmt = self._store.select(lease_spawns, func.count()).where(lease_spawns.c.lease_id == lease_id)
        with self._store.connect() as conn:
            return int(conn.execute(stmt).scalar_one())

    def latest_spawn_harness_version(self, lease_id: str) -> str | None:
        # `id` orders "newest generation" here exactly as `_open_provisional_spawn_id`
        # does — insertion order is the ordering fact, not `spawned_at`.
        stmt = (
            self._store.select(lease_spawns, lease_spawns.c.harness_version)
            .where(lease_spawns.c.lease_id == lease_id)
            .order_by(lease_spawns.c.id.desc())
            .limit(1)
        )
        with self._store.connect() as conn:
            return conn.execute(stmt).scalar_one_or_none()

    def latest_spawn_harness_versions(
        self, lease_ids: Sequence[str], *, transaction: RunnerReadTransaction | None = None
    ) -> dict[str, str | None]:
        if not lease_ids:
            return {}
        result: dict[str, str | None] = {}
        with read_in(self._store, transaction, "latest_spawn_harness_versions") as conn:
            for batch in id_batches(lease_ids):
                newest = (
                    self._store.select(lease_spawns, func.max(lease_spawns.c.id).label("id"))
                    .where(lease_spawns.c.lease_id.in_(batch))
                    .group_by(lease_spawns.c.lease_id)
                    .subquery()
                )
                stmt = self._store.select(lease_spawns, lease_spawns.c.lease_id, lease_spawns.c.harness_version).join(
                    newest, lease_spawns.c.id == newest.c.id
                )
                for row in conn.execute(stmt):
                    result[str(row.lease_id)] = row.harness_version
        return result

    def spawn_settings(self, lease_id: str, generation: int) -> SpawnSettings | None:
        stmt = (
            self._store.select(
                lease_spawns,
                lease_spawns.c.host_settings_revision,
                lease_spawns.c.runner_settings_revision,
                lease_spawns.c.transcripts_root,
            )
            .where(lease_spawns.c.lease_id == lease_id)
            .order_by(lease_spawns.c.id)
            .offset(generation - 1)
            .limit(1)
        )
        with self._store.connect() as conn:
            row = conn.execute(stmt).one_or_none()
        return SpawnSettings(*row) if row is not None else None

    def spawn_settings_for(self, keys: Sequence[tuple[str, int]]) -> dict[tuple[str, int], SpawnSettings]:
        result: dict[tuple[str, int], SpawnSettings] = {}
        if not keys:
            return result
        with self._store.connect() as conn:
            for batch in id_batches(sorted(set(keys))):
                # A generation is its row's 1-based position in `id` order within its lease —
                # the same ordinal `spawn_settings` reads with its offset.
                ordered = self._store.select(
                    lease_spawns,
                    lease_spawns.c.lease_id,
                    func.row_number()
                    .over(partition_by=lease_spawns.c.lease_id, order_by=lease_spawns.c.id)
                    .label("generation"),
                    lease_spawns.c.host_settings_revision,
                    lease_spawns.c.runner_settings_revision,
                    lease_spawns.c.transcripts_root,
                ).where(lease_spawns.c.lease_id.in_(sorted({lease_id for lease_id, _ in batch})))
                numbered = ordered.subquery()
                stmt = self._store.select(numbered).where(
                    or_(
                        *(
                            and_(numbered.c.lease_id == lease_id, numbered.c.generation == generation)
                            for lease_id, generation in batch
                        )
                    )
                )
                for row in conn.execute(stmt):
                    result[(str(row.lease_id), int(row.generation))] = SpawnSettings(
                        row.host_settings_revision, row.runner_settings_revision, row.transcripts_root
                    )
        return result

    def latest_spawn_settings(
        self, lease_ids: Sequence[str], *, transaction: RunnerReadTransaction | None = None
    ) -> dict[str, SpawnSettings]:
        result: dict[str, SpawnSettings] = {}
        if not lease_ids:
            return result
        with read_in(self._store, transaction, "latest_spawn_settings") as conn:
            for batch in id_batches(lease_ids):
                newest = (
                    self._store.select(lease_spawns, func.max(lease_spawns.c.id).label("id"))
                    .where(lease_spawns.c.lease_id.in_(batch))
                    .group_by(lease_spawns.c.lease_id)
                    .subquery()
                )
                stmt = self._store.select(
                    lease_spawns,
                    lease_spawns.c.lease_id,
                    lease_spawns.c.host_settings_revision,
                    lease_spawns.c.runner_settings_revision,
                    lease_spawns.c.transcripts_root,
                ).join(newest, lease_spawns.c.id == newest.c.id)
                for row in conn.execute(stmt):
                    result[str(row.lease_id)] = SpawnSettings(
                        row.host_settings_revision, row.runner_settings_revision, row.transcripts_root
                    )
        return result

    # --- writes -------------------------------------------------------------

    def record_heartbeat(self, *, lease_id: str, beat_at: datetime) -> None:
        with self._store.begin() as conn:
            conn.execute(self._store.insert(heartbeats).values(lease_id=lease_id, beat_at=beat_at))
        _log.debug("heartbeat recorded", lease_id=lease_id)

    def prune_heartbeats(self, *, now: datetime, retention: timedelta) -> int:
        cutoff = now - retention
        newest_beat = heartbeats.alias("newest_beat")
        latest_beat = (
            self._store.select(newest_beat, func.max(newest_beat.c.beat_at))
            .where(newest_beat.c.lease_id == heartbeats.c.lease_id)
            .scalar_subquery()
        )
        with self._store.begin() as conn:
            # `< latest_beat` (never `<=`) keeps EVERY row tied for newest — a same-instant
            # pair is not a superseded beat, so neither is pruned out from under the other.
            result = conn.execute(
                self._store.delete(heartbeats).where(
                    and_(heartbeats.c.beat_at < cutoff, heartbeats.c.beat_at < latest_beat)
                )
            )
        return result.rowcount

    def record_spawn(
        self,
        lease_id: str,
        *,
        pid: int,
        process_start_time: str,
        spawned_at: datetime,
        session: SessionReference,
        harness_version: str | None = None,
        pgid: int | None = None,
        host_settings_revision: int | None = None,
        runner_settings_revision: int | None = None,
        transcripts_root: str | None = None,
        transaction: RunnerTransaction | None = None,
    ) -> int:
        with lease_write_in(self._store, transaction, lease_id, "record_spawn") as conn:
            conn.execute(
                self._store.update(leases)
                .where(leases.c.lease_id == lease_id)
                .values(
                    pid=pid,
                    process_start_time=process_start_time,
                    session_id=session.session_id,
                    harness_id=session.harness_id,
                    # `pgid` defaults `None`: an unknowing caller must not leave a
                    # PRIOR generation's stale group standing rather than reading "unknown".
                    pgid=pgid,
                )
            )
            # One transaction with the in-place pid rewrite: the spawn generation and the process
            # it describes are one fact, and a crash between them would leave the two disagreeing.
            conn.execute(
                self._store.insert(lease_spawns).values(
                    lease_id=lease_id,
                    spawned_at=spawned_at,
                    harness_id=session.harness_id,
                    harness_version=harness_version,
                    host_settings_revision=host_settings_revision,
                    runner_settings_revision=runner_settings_revision,
                    transcripts_root=transcripts_root,
                    pid=pid,
                    process_start_time=process_start_time,
                    pgid=pgid,
                    session_id=session.session_id,
                    identified_at=spawned_at,
                )
            )
            generation = _lease_generation(self._store, conn, lease_id)
        _log.info(
            "worker spawned",
            lease_id=lease_id,
            pid=pid,
            session_id=session.session_id,
            harness_id=session.harness_id,
        )
        return generation

    def record_provisional_spawn(
        self,
        lease_id: str,
        *,
        pid: int,
        process_start_time: str,
        pgid: int | None,
        spawned_at: datetime,
        harness_id: str,
        host_settings_revision: int | None = None,
        runner_settings_revision: int | None = None,
        transcripts_root: str | None = None,
    ) -> None:
        with self._store.begin() as conn:
            conn.execute(
                self._store.update(leases)
                .where(leases.c.lease_id == lease_id)
                .values(pid=pid, process_start_time=process_start_time, pgid=pgid)
            )
            conn.execute(
                self._store.insert(lease_spawns).values(
                    lease_id=lease_id,
                    spawned_at=spawned_at,
                    harness_id=harness_id,
                    host_settings_revision=host_settings_revision,
                    runner_settings_revision=runner_settings_revision,
                    transcripts_root=transcripts_root,
                    pid=pid,
                    process_start_time=process_start_time,
                    pgid=pgid,
                )
            )
        _log.info("worker launched — provisional, identity not yet known", lease_id=lease_id, pid=pid, pgid=pgid)

    def record_identified_spawn(
        self,
        lease_id: str,
        *,
        session: SessionReference,
        identified_at: datetime,
        harness_version: str | None = None,
        transaction: RunnerTransaction | None = None,
    ) -> int:
        with lease_write_in(self._store, transaction, lease_id, "record_identified_spawn") as conn:
            provisional_id = _open_provisional_spawn_id(self._store, conn, lease_id)
            conn.execute(
                self._store.update(lease_spawns)
                .where(lease_spawns.c.id == provisional_id)
                .values(session_id=session.session_id, harness_version=harness_version, identified_at=identified_at)
            )
            conn.execute(
                self._store.update(leases)
                .where(leases.c.lease_id == lease_id)
                .values(session_id=session.session_id, harness_id=session.harness_id)
            )
            generation = _lease_generation(self._store, conn, lease_id)
        _log.info(
            "worker identified",
            lease_id=lease_id,
            session_id=session.session_id,
            harness_id=session.harness_id,
        )
        return generation

    def record_identity_failed(self, lease_id: str, *, at: datetime) -> None:
        with self._store.begin() as conn:
            provisional_id = _open_provisional_spawn_id(self._store, conn, lease_id, required=False)
            if provisional_id is None:
                return
            conn.execute(
                self._store.update(lease_spawns)
                .where(lease_spawns.c.id == provisional_id)
                .values(identity_failed_at=at)
            )
        _log.info("worker identity failed — provisional generation closed unidentified", lease_id=lease_id)


_lease_liveness_store_conforms: type[IWriteLeaseLivenessRepository] = LeaseLivenessStore
