"""Who acts in a test, and an in-memory act repository recording what a service wrote."""

from __future__ import annotations

from winter_fleet.hub.auth.reach import EVERY_VERB, Principal, Session
from winter_fleet.hub.domain.accountability.model import Act
from winter_fleet.hub.domain.accountability.ports import ActPage, IWriteActRepository
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction


def person(user_id: str = "usr_test") -> Principal:
    """A signed-in person holding every verb across the tenant."""
    return Principal(user_id=user_id, via=Session(), identity=None, reach=EVERY_VERB, hub_permissions=frozenset())


class RecordedActs:
    """Keeps each act it is handed, oldest first."""

    def __init__(self) -> None:
        self.acts: list[Act] = []

    @property
    def kinds(self) -> list[str]:
        return [act.kind for act in self.acts]

    def chunk_acts(self, chunk_id: str, *, cursor: str | None, limit: int) -> ActPage:
        newest_first = [act for act in reversed(self.acts) if act.chunk_id == chunk_id]
        return ActPage(acts=newest_first[:limit], next_cursor=None)

    def record(self, act: Act, *, transaction: LockedTransaction) -> None:
        self.acts.append(act)


_recorded_acts_conform: type[IWriteActRepository] = RecordedActs
