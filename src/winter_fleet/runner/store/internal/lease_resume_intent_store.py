"""SQLAlchemy adapter for the lease resume-intent repository seam (package-private).

The restart resume-intent mark and its clear."""

from __future__ import annotations

from datetime import datetime

from winter_fleet.foundation.logging import get_logger
from winter_fleet.runner.leases.resume_intent import IWriteLeaseResumeIntentRepository
from winter_fleet.runner.store.internal.base import OPEN_INTENT
from winter_fleet.runner.store.schema import resume_clears, resume_intents
from winter_fleet.runner.store.scoped import RunnerStoreConnections

#: The area whose tables this module writes, matched against each table's ``info["owner"]``.
AREA = "leases"

_log = get_logger("winter_fleet.runner.store")


class LeaseResumeIntentStore:
    """Read-write resume-intent adapter over the runner store engine."""

    def __init__(self, store: RunnerStoreConnections) -> None:
        self._store = store

    # --- reads --------------------------------------------------------------

    def resume_intent_lease_ids(self) -> set[str]:
        stmt = (
            self._store.select(resume_intents, resume_intents.c.lease_id)
            .where(OPEN_INTENT.clause(self._store))
            .distinct()
        )
        return {str(r.lease_id) for r in self._store.all(stmt)}

    # --- writes -------------------------------------------------------------

    def record_resume_intent(self, *, lease_id: str, marked_at: datetime) -> None:
        with self._store.begin() as conn:
            conn.execute(self._store.insert(resume_intents).values(lease_id=lease_id, marked_at=marked_at))
        _log.info("resume intent marked", lease_id=lease_id)

    def record_resume_clear(self, *, lease_id: str, cleared_at: datetime) -> None:
        with self._store.begin() as conn:
            conn.execute(self._store.insert(resume_clears).values(lease_id=lease_id, cleared_at=cleared_at))
        _log.info("resume intent cleared", lease_id=lease_id)


_lease_resume_intent_store_conforms: type[IWriteLeaseResumeIntentRepository] = LeaseResumeIntentStore
