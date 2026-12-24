"""SQLAlchemy adapter for the mark-icon seam (package-private): insert-only rows keyed by tenant and digest."""

from __future__ import annotations

from sqlalchemy.exc import IntegrityError

from winter_fleet.foundation.marks import Icon, IconMediaType
from winter_fleet.hub.domain.kernel.mark_icons import IWriteMarkIcons
from winter_fleet.hub.domain.kernel.transactions import ReadTransaction, Transaction
from winter_fleet.hub.store.schema import mark_icons
from winter_fleet.hub.store.scoped import ScopedConnections
from winter_fleet.hub.store.transactions import connection_in


class MarkIconStore:
    """Read-write mark-icon adapter over the hub store engine."""

    def __init__(self, store: ScopedConnections) -> None:
        self._store = store

    def holds(self, digest: str, *, transaction: ReadTransaction | None = None) -> bool:
        with connection_in(self._store, transaction, "holds") as conn:
            held = self._store.select(mark_icons, mark_icons.c.digest).where(mark_icons.c.digest == digest)
            return conn.execute(held).first() is not None

    def get(self, digest: str) -> Icon | None:
        with self._store.read("get") as conn:
            row = conn.execute(self._store.select(mark_icons).where(mark_icons.c.digest == digest)).one_or_none()
        return None if row is None else Icon(IconMediaType(row.media_type), row.data)

    def hold(self, icon: Icon, *, transaction: Transaction | None = None) -> None:
        with connection_in(self._store, transaction, "hold", write=True) as conn:
            held = self._store.select(mark_icons, mark_icons.c.digest).where(mark_icons.c.digest == icon.digest)
            if conn.execute(held).first() is not None:
                return
            try:
                with conn.begin_nested():
                    conn.execute(
                        self._store.insert(mark_icons).values(
                            digest=icon.digest, media_type=icon.media_type.value, data=icon.data
                        )
                    )
            except IntegrityError:
                pass  # A concurrent write took the digest; it names the same bytes.


_mark_icon_store_conforms: type[IWriteMarkIcons] = MarkIconStore
