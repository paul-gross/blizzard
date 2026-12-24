"""The tenant's mark icons: image bytes held once under their digest, which a marked record names."""

from __future__ import annotations

from typing import Protocol

from winter_fleet.foundation.marks import Icon
from winter_fleet.hub.domain.kernel.transactions import ReadTransaction, Transaction


class IReadMarkIcons(Protocol):
    """Reads the icons held."""

    def holds(self, digest: str, *, transaction: ReadTransaction | None = None) -> bool:
        """Whether the icon with ``digest`` is held, answered without reading its bytes."""
        ...

    def get(self, digest: str) -> Icon | None: ...


class IWriteMarkIcons(IReadMarkIcons, Protocol):
    """Adds the write. An icon is never removed, so a held digest stays held."""

    def hold(self, icon: Icon, *, transaction: Transaction | None = None) -> None:
        """Hold ``icon`` under its digest; a digest already held, or taken by a concurrent write, changes nothing. A
        write naming the digest on a record joins the same ``transaction``."""
        ...
