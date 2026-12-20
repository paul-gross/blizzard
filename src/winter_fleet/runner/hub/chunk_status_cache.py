"""The per-tick chunk-status read seam — the batch projection every
per-chunk read goes through, so a whole ``tick()`` costs at most one hub round-trip per
distinct chunk id instead of one per read site.
"""

from __future__ import annotations

from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Protocol

from winter_fleet.foundation.roles import collaborator
from winter_fleet.runner.hub.client import ChunkNotFoundError, HubClientError, IChunkStatusReader
from winter_fleet.runner.node_steps.chunk_state import ChunkState


@collaborator
@dataclass
class MissingChunkCursor:
    """Round-robin scoped confirmations for batch omissions, shared across loop steps."""

    last: str = ""

    def next(self, chunk_ids: list[str]) -> str | None:
        if not chunk_ids:
            return None
        ordered = sorted(set(chunk_ids))
        selected = next((chunk_id for chunk_id in ordered if chunk_id > self.last), ordered[0])
        self.last = selected
        return selected


class IChunkViews(Protocol):
    """One tick's (or one step's, standalone) view onto the hub's chunk statuses."""

    def get_many(self, chunk_ids: Iterable[str]) -> dict[str, ChunkState]:
        """Read a batch or raise HubClientError without falling back to singular calls."""
        ...

    def get(self, chunk_id: str) -> ChunkState:
        """Raises ``ChunkNotFoundError`` if the hub doesn't know this id, ``HubClientError``
        on transport failure."""
        ...

    def prime(self, chunk_ids: Iterable[str]) -> None:
        """Batch-read every id not already held, best-effort — swallow ``HubClientError`` (a
        failed prime just means every ``get()`` below re-tries its own read)."""
        ...

    def invalidate(self, chunk_id: str) -> None: ...


@dataclass(frozen=True)
class ReadThroughChunkViews:
    """The default, non-memoizing binding — ``get``/``prime`` each issue a fresh
    ``hub.chunk_statuses`` call every time.

    Wraps any ``LoopContext`` not built by ``tick()`` itself, so a step driven directly
    (e.g. by a test) reads the hub on every ``get()``."""

    hub: IChunkStatusReader

    def get_many(self, chunk_ids: Iterable[str]) -> dict[str, ChunkState]:
        return self.hub.chunk_statuses(chunk_ids)

    def get(self, chunk_id: str) -> ChunkState:
        found = self.hub.chunk_statuses([chunk_id])
        view = found.get(chunk_id)
        if view is None:
            raise ChunkNotFoundError(f"chunk {chunk_id} unknown")
        return view

    def prime(self, chunk_ids: Iterable[str]) -> None:
        pass  # nothing to prime into — this binding memoizes nothing

    def invalidate(self, chunk_id: str) -> None:
        pass  # nothing memoized to drop


@dataclass
class MemoizingChunkViewCache:
    """One tick's own memoized view — every distinct chunk id read at most once, unless a
    write this same tick invalidates it.

    ``None`` in ``_cache`` means confirmed absent from the hub this tick — distinguished from
    "not yet read" (absent key), so a repeated ``get()`` on a genuinely-unknown id does not
    re-read the hub only to raise the same ``ChunkNotFoundError`` again."""

    hub: IChunkStatusReader
    _cache: dict[str, ChunkState | None] = field(default_factory=dict[str, ChunkState | None])

    def get(self, chunk_id: str) -> ChunkState:
        if chunk_id not in self._cache:
            # Left uncached on failure (not `except`-caught): a transport failure must not
            # poison the cache with a false absence — the next get() in this tick retries.
            found = self.hub.chunk_statuses([chunk_id])
            self._cache[chunk_id] = found.get(chunk_id)
        view = self._cache[chunk_id]
        if view is None:
            raise ChunkNotFoundError(f"chunk {chunk_id} unknown")
        return view

    def get_many(self, chunk_ids: Iterable[str]) -> dict[str, ChunkState]:
        ids = list(chunk_ids)
        self._load(ids)
        return {chunk_id: view for chunk_id in ids if (view := self._cache[chunk_id]) is not None}

    def prime(self, chunk_ids: Iterable[str]) -> None:
        with suppress(HubClientError):
            self._load(chunk_ids)

    def _load(self, chunk_ids: Iterable[str]) -> None:
        missing = [chunk_id for chunk_id in dict.fromkeys(chunk_ids) if chunk_id not in self._cache]
        if not missing:
            return
        found = self.hub.chunk_statuses(missing)
        for chunk_id in missing:
            self._cache[chunk_id] = found.get(chunk_id)

    def invalidate(self, chunk_id: str) -> None:
        self._cache.pop(chunk_id, None)


_read_through_conforms: type[IChunkViews] = ReadThroughChunkViews


_memoizing_conforms: type[IChunkViews] = MemoizingChunkViewCache
