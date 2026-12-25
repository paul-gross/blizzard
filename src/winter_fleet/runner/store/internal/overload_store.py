"""SQLAlchemy adapter for the provider-overload backoff repository seam (package-private)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, Row, and_, func

from winter_fleet.foundation.instants import iso_utc
from winter_fleet.foundation.logging import get_logger
from winter_fleet.runner.leases.overload import InvocationKind, IWriteOverloadRepository, OverloadExit
from winter_fleet.runner.store.internal.base import Unclosed, Unsuperseded
from winter_fleet.runner.store.internal.transactions import connection_in
from winter_fleet.runner.store.schema import lease_closures, overload_facts, overload_resets
from winter_fleet.runner.store.scoped import RunnerStoreConnections
from winter_fleet.runner.transactions import RunnerReadTransaction

#: The area whose tables this module writes, matched against each table's ``info["owner"]``.
AREA = "overload"

_log = get_logger("winter_fleet.runner.store")

# A later overload fact on the same (lease, epoch) supersedes an earlier one.
_later_overload_facts = overload_facts.alias("later_overload_facts")
_NOT_SUPERSEDED_BY_LATER_OVERLOAD = Unsuperseded(
    _later_overload_facts.c.id,
    (
        _later_overload_facts.c.lease_id == overload_facts.c.lease_id,
        _later_overload_facts.c.epoch == overload_facts.c.epoch,
        _later_overload_facts.c.observed_at > overload_facts.c.observed_at,
    ),
)
# A tie (a clean exit's reset landing on the exact same clock reading as the very next
# overload) must side with the streak, not the reset — mirrors `overload_streak`'s own
# strict `observed_at > since`; a `>=` here would immediately re-close a fresh streak's
# own first fact.
_NOT_SUPERSEDED_BY_RESET = Unsuperseded(
    overload_resets.c.id,
    (
        overload_resets.c.lease_id == overload_facts.c.lease_id,
        overload_resets.c.epoch == overload_facts.c.epoch,
        overload_resets.c.reset_at > overload_facts.c.observed_at,
    ),
)
# `bzh:open-facts-declare-closure`: a hub-terminal chunk retires its lease (`lease_closures`)
# without ever writing a reset or a later overload, so a fact outliving its own lease closes
# here too, whatever lease set a read is scoped to.
_NOT_SUPERSEDED_BY_LEASE_CLOSURE = Unclosed(overload_facts.c.lease_id, lease_closures.c.lease_id)


def _open_overload_fact(store: RunnerStoreConnections) -> list[ColumnElement[bool]]:
    """An overload fact no later overload, reset, or lease closure of ``store``'s runner has closed."""
    return [
        _NOT_SUPERSEDED_BY_LATER_OVERLOAD.clause(store),
        _NOT_SUPERSEDED_BY_RESET.clause(store),
        _NOT_SUPERSEDED_BY_LEASE_CLOSURE.clause(store),
    ]


class OverloadStore:
    """Read-write provider-overload-backoff adapter over the runner store engine."""

    def __init__(self, store: RunnerStoreConnections) -> None:
        self._store = store

    def overload_streak(self, lease_id: str, epoch: int) -> int:
        st = self._store
        with self._store.connect() as conn:
            since = conn.execute(
                st.select(overload_resets, func.max(overload_resets.c.reset_at)).where(
                    and_(overload_resets.c.lease_id == lease_id, overload_resets.c.epoch == epoch)
                )
            ).scalar_one_or_none()
            conditions = [overload_facts.c.lease_id == lease_id, overload_facts.c.epoch == epoch]
            if since is not None:
                conditions.append(overload_facts.c.observed_at > since)
            return int(conn.execute(st.select(overload_facts, func.count()).where(and_(*conditions))).scalar_one())

    def open_overload_facts(self, *, transaction: RunnerReadTransaction | None = None) -> list[OverloadExit]:
        stmt = self._store.select(overload_facts).where(
            overload_facts.c.resume_after.is_not(None), *_open_overload_fact(self._store)
        )
        with connection_in(self._store, transaction, "open_overload_facts") as conn:
            return [self._row_to_record(r) for r in conn.execute(stmt)]

    def record_overload(
        self,
        *,
        lease_id: str,
        chunk_id: str,
        epoch: int,
        generation: int,
        invocation_kind: InvocationKind,
        invocation_identity: str,
        streak_ordinal: int,
        observed_at: datetime,
        resume_after: datetime | None,
    ) -> OverloadExit | None:
        # Check-then-insert (`bzh:sql-portable`).
        with self._store.begin() as conn:
            existing = conn.execute(
                self._store.select(overload_facts).where(
                    and_(
                        overload_facts.c.lease_id == lease_id,
                        overload_facts.c.epoch == epoch,
                        overload_facts.c.invocation_kind == invocation_kind,
                        overload_facts.c.invocation_identity == invocation_identity,
                    )
                )
            ).one_or_none()
            if existing is not None:
                return self._row_to_record(existing)
            conn.execute(
                self._store.insert(overload_facts).values(
                    lease_id=lease_id,
                    chunk_id=chunk_id,
                    epoch=epoch,
                    generation=generation,
                    invocation_kind=invocation_kind,
                    invocation_identity=invocation_identity,
                    streak_ordinal=streak_ordinal,
                    observed_at=observed_at,
                    resume_after=resume_after,
                )
            )
        _log.info(
            "provider overload recorded",
            lease_id=lease_id,
            epoch=epoch,
            invocation_kind=invocation_kind,
            streak_ordinal=streak_ordinal,
            resume_after=iso_utc(resume_after) if resume_after else None,
        )
        return None

    def record_reset(self, *, lease_id: str, epoch: int, at: datetime) -> None:
        with self._store.begin() as conn:
            conn.execute(self._store.insert(overload_resets).values(lease_id=lease_id, epoch=epoch, reset_at=at))
        _log.info("provider overload streak reset", lease_id=lease_id, epoch=epoch)

    @staticmethod
    def _row_to_record(r: Row[Any]) -> OverloadExit:
        return OverloadExit(
            lease_id=str(r.lease_id),
            chunk_id=str(r.chunk_id),
            epoch=int(r.epoch),
            generation=int(r.generation),
            invocation_kind=r.invocation_kind,
            invocation_identity=str(r.invocation_identity),
            streak_ordinal=int(r.streak_ordinal),
            observed_at=r.observed_at,
            resume_after=r.resume_after,
        )


_overload_store_conforms: type[IWriteOverloadRepository] = OverloadStore
