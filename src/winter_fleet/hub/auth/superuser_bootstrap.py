"""The superuser-bootstrap repository seam — read/write Protocols (``bzh:repository-split``).

Backs the ``superuser_bootstrap`` singleton row: a domain-only seam, never reached
from the edge."""

from __future__ import annotations

from typing import Protocol

from winter_fleet.hub.auth.models import SuperuserBootstrap


class IReadSuperuserBootstrapRepository(Protocol):
    """Read-only lookup of the singleton bootstrap row."""

    def get(self) -> SuperuserBootstrap | None: ...


class IWriteSuperuserBootstrapRepository(IReadSuperuserBootstrapRepository, Protocol):
    """Adds the bootstrap writes."""

    def upsert(self, bootstrap: SuperuserBootstrap) -> None:
        """Replace the singleton row with ``bootstrap`` (there is ever at most one)."""
        ...

    def clear(self) -> None:
        """Delete the singleton row outright — ``auth.superuser`` was unset."""
        ...
