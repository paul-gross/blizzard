"""The seam over the per-lease scratch directory a worker session stages drafts, notes, and
pulled assets in — `WR_TMPDIR`. Driver: ``src/winter_fleet/runner/process/internal/worker_scratch_dirs.py``."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Protocol


class ScratchOwnershipMismatchError(OSError):
    """A lease's scratch path holds a directory this runner did not create for it — another inode, or a directory
    on another device than the one holding it. Only that lease's job stops: its launch site escalates it."""

    def __init__(self, path: Path) -> None:
        super().__init__(f"Scratch directory ownership mismatch: {path}")
        self.path = path


class IWorkerScratchDirs(Protocol):
    """One runner's per-lease scratch-directory layout (``""`` paths mean it is disabled)."""

    def path(self, lease_id: str) -> str:
        """This lease's scratch directory, whether or not it exists yet — or ``""`` when disabled."""
        ...

    def ensure(self, lease_id: str) -> str:
        """Create this lease's directory, owner-only, if it does not already exist; return its
        path (``""`` when disabled). Idempotent — safe on every spawn, resume, and judge of the
        same lease, and recreates a directory lost to anything short of lease closure. Raises
        :class:`ScratchOwnershipMismatchError` when the lease's path holds a directory it does not own."""
        ...

    def remove(self, lease_id: str) -> None:
        """Best-effort recursive removal of this lease's directory; never raises."""
        ...

    def sweep_orphans(self, active_lease_ids: Iterable[str]) -> int:
        """Remove only the entries this runner's ownership records name as closed or orphaned
        (not in ``active_lease_ids``); unknown, malformed and foreign entries are left alone.
        Returns the count removed; an entry that vanishes mid-sweep is a no-op, not a fault."""
        ...
