"""``jwt_jti_seen`` adapter over ``RunnerStoreConnections`` (package-private).

Implements :class:`~winter_fleet.runner.auth.jti_cache.IJtiCache`. ``IntegrityError`` is the one
``sqlalchemy`` name held locally — a primary-key collision on ``jti`` *is* the replay check.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy.exc import IntegrityError

from winter_fleet.foundation.clock import IClock
from winter_fleet.runner.auth.jti_cache import IJtiCache
from winter_fleet.runner.store.schema import jwt_jti_seen
from winter_fleet.runner.store.scoped import RunnerStoreConnections

#: The area whose tables this module writes, matched against each table's ``info["owner"]``.
AREA = "jti_cache"


class JtiCacheRepository:
    """Read-write ``jwt_jti_seen`` adapter over ``RunnerStoreConnections``."""

    def __init__(self, store: RunnerStoreConnections, clock: IClock) -> None:
        self._store = store
        self._clock = clock

    def check_and_record(self, jti: str, *, aud: str, expires_at: datetime) -> bool:
        # A single-txn insert under the `jti` primary key IS the check-and-record;
        # the prune ahead of it drops only expired rows (tests/unit/runner/store/internal/test_jti_cache.py).
        try:
            with self._store.begin() as conn:
                conn.execute(jwt_jti_seen.delete().where(jwt_jti_seen.c.expires_at < self._clock.now()))
                conn.execute(jwt_jti_seen.insert().values(jti=jti, aud=aud, expires_at=expires_at))
        except IntegrityError:
            return False
        return True


_jti_cache_conforms: type[IJtiCache] = JtiCacheRepository
