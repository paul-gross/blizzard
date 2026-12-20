"""Objects built from configured records, kept under the revisions they were built from.

The store stays the only answer to what is configured (``bzh:config-read-on-use``): every hand-out is judged against
revisions read from the store, at the hand-out or ahead of it by a caller holding several, so a cold cache, a warm
one, and a second process's cache hand out equivalent objects for the same revisions."""

from __future__ import annotations

# Guards this process's own cache entries, never a store write.
# ast-grep-ignore: bzh:store-exclusive-write
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol, cast, runtime_checkable

from winter_fleet.foundation.roles import adapter_model
from winter_fleet.hub.domain.config.changes import RecordKind
from winter_fleet.hub.domain.config.revisions import ConfigRevisions, IReadConfigRevisions


@runtime_checkable
class SupportsClose(Protocol):
    def close(self) -> None: ...


@adapter_model
@dataclass(frozen=True)
class CacheKey:
    kind: RecordKind
    key: str
    revision: int
    secret_name: str | None
    secret_revision: int | None
    #: The revision of the forge the record names, so an edit to the forge rebuilds every object built from it.
    forge_revision: int | None = None
    #: The credential the record acts with and its revision, so an edit to the credential rebuilds every object built
    #: from it; for a credential referrer, ``secret_name`` and ``secret_revision`` are the credential's secret's.
    credential_id: str | None = None
    credential_revision: int | None = None

    @classmethod
    def of(cls, kind: RecordKind, key: str, revisions: ConfigRevisions) -> CacheKey:
        return cls(
            kind,
            key,
            revisions.revision,
            revisions.secret_name,
            revisions.secret_revision,
            revisions.forge_revision,
            revisions.credential_id,
            revisions.credential_revision,
        )


class ConfigObjectCache:
    """Process-local built objects keyed by record revision. A replaced or vanished entry's
    object is closed when it has a ``close`` — one replacement later, not at once, so a caller
    still mid-request on the object it was handed is not cut off by an edit landing under it."""

    def __init__(self, revisions: IReadConfigRevisions) -> None:
        self._revisions = revisions
        self._entries: dict[tuple[RecordKind, str], tuple[CacheKey, object]] = {}
        self._superseded: dict[tuple[RecordKind, str], object] = {}
        # Reentrant: garbage collection can run the tenant scope's finalizer, and so ``close``, on the thread that
        # is building under this lock.
        self._lock = threading.RLock()
        self._closes = 0
        #: Entries installed so far, and the count each record's newest entry was installed at.
        self._installs = 0
        self._installed: dict[tuple[RecordKind, str], int] = {}

    def get[T](self, kind: RecordKind, key: str, build: Callable[[], T]) -> T | None:
        """The object built for the record's current revisions, building it on a miss;
        ``None`` when no such record exists. ``build`` reads the record itself."""
        return self.get_under(kind, key, self._revisions.revisions(kind, key), build)

    def revisions_for(self, kind: RecordKind, keys: Sequence[str]) -> dict[str, ConfigRevisions]:
        """The current revisions of each of ``keys`` in one read, for a caller handing out several records' objects
        through :meth:`get_since` under a :meth:`mark` taken first; a key with no record is dropped."""
        return self._revisions.revisions_for(kind, keys)

    def mark(self) -> int:
        """Where the cache's installs stand: taken before reading revisions ahead, for :meth:`get_since`."""
        with self._lock:
            return self._installs

    def get_since[T](
        self,
        kind: RecordKind,
        key: str,
        mark: int,
        current: ConfigRevisions | None,
        build: Callable[[], T],
        reread: Callable[[], T | None],
    ) -> T | None:
        """:meth:`get_under` against ``current``, read some while ago, after ``mark`` was taken. When an object for
        other revisions was installed since, ``current`` may be the older, so ``reread`` answers instead and the newer
        object stays installed."""
        with self._lock:
            held = self._entries.get((kind, key))
            matches = held is not None and current is not None and held[0] == CacheKey.of(kind, key, current)
            if not matches and self._installed.get((kind, key), 0) > mark:
                return reread()
            return self.get_under(kind, key, current, build)

    def get_under[T](
        self, kind: RecordKind, key: str, current: ConfigRevisions | None, build: Callable[[], T]
    ) -> T | None:
        """:meth:`get` against ``current``, the record's revisions the caller has just read — ``None`` when it has no
        record."""
        with self._lock:
            held = self._entries.get((kind, key))
            if current is None:
                if held is not None:
                    del self._entries[(kind, key)]
                    self._supersede(kind, key, held[1])
                return None
            wanted = CacheKey.of(kind, key, current)
            if held is not None and held[0] == wanted:
                return cast(T, held[1])
            closes = self._closes
            built = build()
            if closes != self._closes:
                # Closed while building: closed and forgotten like every other object the cache held.
                _close(built)
                return built
            self._entries[(kind, key)] = (wanted, built)
            self._installs += 1
            self._installed[(kind, key)] = self._installs
            if held is not None:
                self._supersede(kind, key, held[1])
        return built

    def drop(self, kind: RecordKind, key: str, built: object) -> None:
        """Set ``built`` aside if it is still the record's object, so the next hand-out builds afresh."""
        with self._lock:
            held = self._entries.get((kind, key))
            if held is not None and held[1] is built:
                del self._entries[(kind, key)]
                self._supersede(kind, key, built)

    def close(self) -> None:
        """Close and forget every object built or set aside — the tenant they were built for is no longer
        served; a later hand-out builds afresh."""
        with self._lock:
            held = [obj for _, obj in self._entries.values()] + list(self._superseded.values())
            self._entries.clear()
            self._superseded.clear()
            self._closes += 1
        for obj in held:
            _close(obj)

    def _supersede(self, kind: RecordKind, key: str, replaced: object) -> None:
        """Close what an earlier replacement set aside, and set ``replaced`` aside in its place."""
        older = self._superseded.pop((kind, key), None)
        self._superseded[(kind, key)] = replaced
        if older is not None:
            _close(older)


def _close(obj: object) -> None:
    if isinstance(obj, SupportsClose):
        obj.close()


__all__ = ["CacheKey", "ConfigObjectCache", "SupportsClose"]
